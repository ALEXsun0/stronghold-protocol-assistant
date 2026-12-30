/* 干员头像图鉴选择器、装备图鉴选择器、2 秒可视化校位弹窗 */
import {
  $, apiPost, avatarUrl, canShopBuyGear, gearIconUrl, gearMeta, liveGearCap,
  MAJOR_BOND_NAMES, opMeta, renderDirty, ROMAN_TIER, scheduleSave, sendCommand,
  state, toast, totalKeepCount,
} from "./state.js";

let syncFromAuditCb = () => {};
export function setPickersCallbacks({ syncFromAudit }) {
  if (syncFromAudit) syncFromAuditCb = syncFromAudit;
}

/* ==================== 干员头像选择器 ==================== */

function rankBadgeInfo(name) {
  const m = opMeta(name);
  if (state.pickerSort === "tier" && m.tier) {
    return { text: `${ROMAN_TIER[m.tier] || m.tier}阶`, cls: `rank-${m.tier}` };
  }
  if (m.rarity) {
    return { text: `${m.rarity}★`, cls: `rank-${m.rarity}` };
  }
  return null;
}

function sortedOperators(names) {
  const idxMap = new Map(state.operators.map((n, i) => [n, i]));
  return [...names].sort((a, b) => {
    const ma = opMeta(a);
    const mb = opMeta(b);
    if (state.pickerSort === "tier") {
      const dt = (mb.tier || 0) - (ma.tier || 0);
      if (dt !== 0) return dt;
      const dr = (mb.rarity || 0) - (ma.rarity || 0);
      if (dr !== 0) return dr;
    } else {
      const dr = (mb.rarity || 0) - (ma.rarity || 0);
      if (dr !== 0) return dr;
      const dt = (mb.tier || 0) - (ma.tier || 0);
      if (dt !== 0) return dt;
    }
    return (idxMap.get(a) ?? 9999) - (idxMap.get(b) ?? 9999);
  });
}

function filterOperators(names) {
  let list = names;
  const bond = state.pickerBond;
  if (bond === "__on_gain__") {
    list = list.filter((n) => Boolean((opMeta(n).gain_bonds || []).length));
  } else if (bond && bond !== "all") {
    list = list.filter((n) => (opMeta(n).bonds || []).includes(bond));
  }
  const f = state.pickerFilter;
  if (f === "all") return list;
  if (state.pickerSort === "tier") {
    if (f === "season") return list.filter((n) => (opMeta(n).tier || 0) > 0);
    const lvl = Number(f);
    return list.filter((n) => (opMeta(n).tier || 0) === lvl);
  }
  if (f === "low") {
    return list.filter((n) => {
      const r = opMeta(n).rarity || 0;
      return r > 0 && r <= 4;
    });
  }
  const star = Number(f);
  return list.filter((n) => (opMeta(n).rarity || 0) === star);
}

function renderBondBar() {
  const bar = $("picker-bond-bar");
  if (!bar) return;
  bar.innerHTML = "";
  const addBtn = (val, label, extraCls = "") => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "bond-btn" + (extraCls ? ` ${extraCls}` : "") + (state.pickerBond === val ? " active" : "");
    btn.dataset.bond = val;
    btn.textContent = label;
    btn.addEventListener("click", () => {
      state.pickerBond = val;
      renderPickerGrid();
    });
    bar.appendChild(btn);
  };
  addBtn("all", "全部盟约");
  if (state.stackers.length) {
    addBtn("__on_gain__", `<获得时>叠层 ${state.stackers.length}`, "is-special");
  }
  const isMajor = (b) => b.group === "major" || (!b.group && MAJOR_BOND_NAMES.has(b.name));
  const orderedBonds = [...state.bonds].sort((a, b) => {
    const ga = isMajor(a) ? 0 : (a.no_stack ? 2 : 1);
    const gb = isMajor(b) ? 0 : (b.no_stack ? 2 : 1);
    if (ga !== gb) return ga - gb;
    const sa = Number.isFinite(a.sort_id) ? a.sort_id : 99;
    const sb = Number.isFinite(b.sort_id) ? b.sort_id : 99;
    if (sa !== sb) return sa - sb;
    return (b.count || 0) - (a.count || 0);
  });
  const majorBonds = orderedBonds.filter((b) => b && b.name && isMajor(b));
  const minorBonds = orderedBonds.filter((b) => b && b.name && !isMajor(b));
  const addSep = (text) => {
    const sp = document.createElement("span");
    sp.className = "bond-group-tag";
    sp.textContent = text;
    bar.appendChild(sp);
  };
  if (majorBonds.length) {
    addSep("大盟约");
    majorBonds.forEach((b) => addBtn(b.name, `${b.name} ${b.count || (b.operators || []).length}`, "is-major"));
  }
  if (minorBonds.length) {
    addSep("小盟约");
    minorBonds.forEach((b) => addBtn(b.name, `${b.name} ${b.count || (b.operators || []).length}`));
  }
}

function renderFilterBar() {
  const bar = $("picker-filter-bar");
  bar.innerHTML = "";
  const options = state.pickerSort === "tier"
    ? [
        ["all", "全部"], ["season", "仅本赛季"],
        ["6", "VI阶"], ["5", "V阶"], ["4", "IV阶"],
        ["3", "III阶"], ["2", "II阶"], ["1", "I阶"],
      ]
    : [["all", "全部"], ["6", "6★"], ["5", "5★"], ["low", "4★及以下"]];
  if (!options.some(([val]) => val === state.pickerFilter)) {
    state.pickerFilter = "all";
  }
  options.forEach(([val, label]) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "filter-btn" + (state.pickerFilter === val ? " active" : "");
    btn.textContent = label;
    btn.addEventListener("click", () => {
      state.pickerFilter = val;
      renderPickerGrid();
    });
    bar.appendChild(btn);
  });
}

function toggleHotOperator(name) {
  const hot = state.config.hot_operators || (state.config.hot_operators = []);
  const idx = hot.indexOf(name);
  if (idx >= 0) {
    hot.splice(idx, 1);
    toast(`已将「${name}」移出卫戍常用快选。`);
  } else {
    hot.push(name);
    toast(`已收藏「${name}」到卫戍常用快选。`);
    if (!state.offline) {
      sendCommand("prefetch_avatars", { names: [name] });
    }
  }
  renderPickerGrid();
  scheduleSave(true);
}

function makeAvatarTile(name, pickedSet, hotSet, { inHotSection = false } = {}) {
  const btn = document.createElement("button");
  btn.type = "button";
  const picked = pickedSet.has(name);
  const starred = hotSet.has(name);
  const editing = state.pickerEditHot;
  btn.className = "avatar-tile"
    + (!editing && picked ? " is-picked" : "")
    + (editing ? " is-editing" : "");
  const img = document.createElement("img");
  img.src = avatarUrl(name);
  img.alt = name;
  img.loading = "lazy";
  const label = document.createElement("span");
  label.className = "avatar-tile-name";
  label.textContent = name;
  btn.append(img, label);

  const badge = rankBadgeInfo(name);
  if (badge) {
    const tag = document.createElement("span");
    tag.className = `avatar-rank-tag ${badge.cls}`;
    tag.textContent = badge.text;
    btn.appendChild(tag);
  }

  const meta = opMeta(name);
  if (!editing && (meta.bonds || []).length) {
    const t = meta.tier ? `${ROMAN_TIER[meta.tier] || meta.tier}阶 · ` : "";
    const og = meta.on_gain ? ` · ${meta.on_gain}` : "";
    btn.title = `${name}（${t}${meta.bonds.join(" / ")}）${og}`;
  }

  if (editing) {
    const mk = document.createElement("span");
    if (inHotSection) {
      mk.className = "avatar-edit-mark is-remove";
      mk.textContent = "×";
      btn.title = `将「${name}」移出常用快选`;
    } else {
      mk.className = "avatar-edit-mark" + (starred ? " is-starred" : "");
      mk.textContent = starred ? "★" : "☆";
      btn.title = starred ? `取消收藏「${name}」` : `收藏「${name}」到常用快选`;
    }
    btn.appendChild(mk);
  } else if (picked) {
    const mark = document.createElement("span");
    mark.className = "avatar-picked-mark";
    mark.textContent = "✓";
    btn.appendChild(mark);
  }

  btn.addEventListener("click", () => {
    if (state.pickerEditHot) {
      toggleHotOperator(name);
      return;
    }
    const list = state.config[state.pickerKind];
    const existingIdx = list.findIndex((r) => r.name === name);
    if (state.pickerKind === "beacon_targets") {
      if (existingIdx >= 0) {
        list.splice(existingIdx, 1);
        toast(`已将「${name}」移出联机信标发货名单。`);
      } else {
        list.push({ name, enabled: true, quota: 3, sent: 0 });
        toast(`已将「${name}」加入信标发货名单（默认发 3 只）。`);
      }
      renderDirty();
      renderPickerGrid();
      scheduleSave();
      return;
    }
    if (existingIdx >= 0) {
      const otherKey = state.pickerKind === "targets" ? "earn_targets" : "targets";
      const inOther = state.config[otherKey].some((r) => r.name === name);
      if (Object.values(state.config.initial).includes(name) && !inOther) {
        toast(`「${name}」正在持有登记中，请先清状态再取消。`, true);
        return;
      }
      list.splice(existingIdx, 1);
      toast(`已移出「${name}」。`);
    } else {
      list.push({ name, enabled: true, action: state.pickerAction });
      toast(`已添加「${name}」（${state.pickerAction}）。`);
    }
    if (Object.keys(state.scannedBench).length) syncFromAuditCb();
    renderDirty();
    renderPickerGrid();
    scheduleSave();
  });
  return btn;
}

export function openPicker(listKey) {
  state.pickerKind = listKey;
  state.pickerShowAll = false;
  state.pickerEditHot = false;
  state.pickerBond = "all";
  $("picker-title").textContent = listKey === "targets"
    ? "选择主目标干员"
    : listKey === "beacon_targets"
      ? "选择联机信标发货干员（请勿选免费自编干员）"
      : "选择卫戍运营干员";
  const actSeg = document.querySelector(".action-segment");
  if (actSeg) actSeg.classList.toggle("hidden", listKey === "beacon_targets");
  $("picker-search").value = "";
  renderPickerGrid();
  $("picker-modal").classList.remove("hidden");
  $("picker-search").focus();
}

export function closePicker() {
  state.pickerEditHot = false;
  $("picker-modal").classList.add("hidden");
}

export function renderPickerGrid() {
  const query = $("picker-search").value.trim().toLowerCase();
  const pickedSet = new Set(state.config[state.pickerKind].map((r) => r.name));
  const hotList = (state.config.hot_operators || []).filter((n) => state.operators.includes(n));
  const hotSet = new Set(hotList);

  document.querySelectorAll(".sort-segment .seg-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.sort === state.pickerSort)
  );
  renderFilterBar();
  renderBondBar();

  const editBtn = $("picker-edit-hot");
  const resetBtn = $("picker-reset-hot");
  editBtn.textContent = state.pickerEditHot ? "完成编辑" : "编辑常用";
  editBtn.className = state.pickerEditHot ? "btn btn-primary btn-sm" : "btn btn-subtle btn-sm";
  resetBtn.classList.toggle("hidden", !state.pickerEditHot);

  const hotSection = $("picker-hot-section");
  const hotGrid = $("picker-hot-grid");
  hotGrid.innerHTML = "";
  const hideHot = Boolean(query) || state.pickerBond !== "all";
  if (!hideHot || state.pickerEditHot) {
    hotSection.classList.remove("hidden");
    $("picker-hot-title").textContent = state.pickerEditHot
      ? `编辑常用快选（点上方 × 移除，点下方 ☆ 收藏 · 共 ${hotList.length} 位）`
      : `卫戍常用快选（${hotList.length} 位）`;
    if (!hotList.length) {
      const emp = document.createElement("div");
      emp.className = "op-empty";
      emp.style.gridColumn = "1 / -1";
      emp.textContent = "常用列表为空，点「编辑常用」后在下方图鉴点 ☆ 收藏常用干员";
      hotGrid.appendChild(emp);
    } else {
      hotList.forEach((name) => hotGrid.appendChild(makeAvatarTile(name, pickedSet, hotSet, { inHotSection: true })));
    }
  } else {
    hotSection.classList.add("hidden");
  }

  const filteredPool = filterOperators(state.operators);
  const basePool = query
    ? filteredPool.filter((n) =>
        n.toLowerCase().includes(query)
        || (opMeta(n).bonds || []).some((b) => b.toLowerCase().includes(query))
      )
    : filteredPool;
  const ordered = sortedOperators(basePool);

  const limit = (query || state.pickerShowAll || state.pickerFilter !== "all" || state.pickerBond !== "all") ? ordered.length : 84;
  const allGrid = $("picker-all-grid");
  allGrid.innerHTML = "";
  ordered.slice(0, limit).forEach((name) => allGrid.appendChild(makeAvatarTile(name, pickedSet, hotSet)));

  if (!query && !state.pickerShowAll && state.pickerFilter === "all" && state.pickerBond === "all" && ordered.length > limit) {
    const more = document.createElement("button");
    more.type = "button";
    more.className = "avatar-tile";
    const sp = document.createElement("span");
    sp.className = "avatar-tile-name";
    sp.textContent = `展开其余 ${ordered.length - limit} 人`;
    more.appendChild(sp);
    more.addEventListener("click", () => {
      state.pickerShowAll = true;
      renderPickerGrid();
    });
    allGrid.appendChild(more);
  }

  const sortHint = state.pickerSort === "tier" ? "按卫戍阶级 VI→I" : "按干员星级 6★→1★";
  const bondLabel = state.pickerBond === "all"
    ? ""
    : state.pickerBond === "__on_gain__"
      ? " · <获得时>叠层"
      : ` · 【${state.pickerBond}】盟约`;
  $("picker-all-title").textContent = query
    ? `搜索结果（${ordered.length} 位${bondLabel} · ${sortHint}）`
    : `干员图鉴（${ordered.length} 位${bondLabel} · ${sortHint}）`;
  $("picker-foot-info").textContent = `当前列表已选 ${pickedSet.size} 位 ｜ 本机已缓存头像 ${state.cachedAvatars} 张`;
}

/* ==================== 装备图鉴分类选择器 ==================== */

export function openGearPicker() {
  $("gear-picker-search").value = "";
  const autoChk = $("gear-picker-auto-buy");
  if (autoChk) autoChk.checked = state.gearPickerAutoBuy;
  renderGearPicker();
  $("gear-picker-modal").classList.remove("hidden");
  $("gear-picker-search").focus();
}

export function closeGearPicker() {
  $("gear-picker-modal").classList.add("hidden");
}

export function renderGearPicker() {
  const c = state.config;
  if (!c) return;
  c.buy_keep = Array.isArray(c.buy_keep) ? c.buy_keep : [];
  const query = ($("gear-picker-search").value || "").trim().toLowerCase();
  const keepMap = c.keep || {};
  const buySet = new Set(c.buy_keep);

  const tierBar = $("gear-tier-filter-bar");
  tierBar.innerHTML = "";
  const tierOpts = [
    ["all", `全部 (${state.items.length})`],
    ["6", "VI阶"], ["5", "V阶"], ["4", "IV阶"],
    ["3", "III阶"], ["2", "II阶"], ["1", "I阶"], ["0", "专属/事件"],
  ];
  tierOpts.forEach(([val, lbl]) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "filter-btn" + (state.gearPickerTier === val ? " active" : "");
    btn.dataset.gearTier = val;
    btn.textContent = lbl;
    btn.addEventListener("click", () => {
      state.gearPickerTier = val;
      renderGearPicker();
    });
    tierBar.appendChild(btn);
  });

  const attrBar = $("gear-attr-filter-bar");
  attrBar.innerHTML = "";
  const shopCnt = state.items.filter((n) => gearMeta(n).in_shop).length;
  const mergeCnt = state.items.filter((n) => gearMeta(n).can_merge && gearMeta(n).in_shop).length;
  const singleCnt = state.items.filter((n) => !gearMeta(n).can_merge && gearMeta(n).in_shop).length;
  const pickedCnt = Object.keys(keepMap).length;
  const attrOpts = [
    ["all", "全部属性"],
    ["shop", `商店直售 ${shopCnt}`],
    ["merge", `可2合1精锐 ${mergeCnt}`],
    ["single", `单件不合 ${singleCnt}`],
    ["picked", `已选清单 ${pickedCnt}`],
  ];
  attrOpts.forEach(([val, lbl]) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "bond-btn"
      + (val === "merge" ? " is-major" : "")
      + (state.gearPickerAttr === val ? " active" : "");
    btn.dataset.gearAttr = val;
    btn.textContent = lbl;
    btn.addEventListener("click", () => {
      state.gearPickerAttr = val;
      renderGearPicker();
    });
    attrBar.appendChild(btn);
  });

  const pool = state.items.filter((name) => {
    const m = gearMeta(name);
    if (state.gearPickerTier !== "all" && String(m.tier || 0) !== state.gearPickerTier) return false;
    if (state.gearPickerAttr === "shop" && !m.in_shop) return false;
    if (state.gearPickerAttr === "merge" && !(m.in_shop && m.can_merge)) return false;
    if (state.gearPickerAttr === "single" && !(m.in_shop && !m.can_merge)) return false;
    if (state.gearPickerAttr === "picked" && !keepMap[name]) return false;
    if (query) {
      const hitName = name.toLowerCase().includes(query);
      const hitDesc = (m.desc || "").toLowerCase().includes(query);
      if (!hitName && !hitDesc) return false;
    }
    return true;
  }).sort((a, b) => {
    const ma = gearMeta(a);
    const mb = gearMeta(b);
    if ((mb.tier || 0) !== (ma.tier || 0)) return (mb.tier || 0) - (ma.tier || 0);
    if (Boolean(mb.in_shop) !== Boolean(ma.in_shop)) return mb.in_shop ? 1 : -1;
    if (Boolean(mb.can_merge) !== Boolean(ma.can_merge)) return mb.can_merge ? 1 : -1;
    return a.localeCompare(b, "zh-CN");
  });

  const body = $("gear-picker-body");
  body.innerHTML = "";

  const makeTile = (name) => {
    const m = gearMeta(name);
    const picked = Boolean(keepMap[name]);
    const buyable = canShopBuyGear(name);
    const isBuy = buyable && buySet.has(name);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "gear-tile" + (picked ? " is-picked" : "");
    btn.dataset.gearName = name;
    const tierTxt = m.tier ? `${ROMAN_TIER[m.tier] || m.tier}阶` : "专属";
    const priceTxt = m.in_shop && m.price ? ` · ${m.price}金` : "";
    const mergeTxt = m.can_merge ? "可2合1精锐" : "单件不合";
    btn.title = `${name}（${tierTxt}${priceTxt} · ${mergeTxt}）${m.desc ? "\n" + m.desc : ""}`;

    const rank = document.createElement("span");
    rank.className = `avatar-rank-tag rank-${m.tier || 1}`;
    rank.textContent = tierTxt;
    btn.appendChild(rank);

    if (picked) {
      const mk = document.createElement("span");
      mk.className = "avatar-picked-mark";
      mk.textContent = "✓";
      btn.appendChild(mk);
    } else if (m.in_shop && m.price) {
      const pt = document.createElement("span");
      pt.className = "gear-price-tag";
      pt.textContent = `${m.price}金`;
      btn.appendChild(pt);
    }

    const img = document.createElement("img");
    img.src = gearIconUrl(name);
    img.alt = name;
    img.loading = "lazy";
    btn.appendChild(img);

    if (picked && isBuy) {
      const bm = document.createElement("span");
      bm.className = "gear-buy-mark";
      bm.textContent = "买";
      btn.appendChild(bm);
    }

    const nm = document.createElement("span");
    nm.className = "gear-tile-name";
    nm.textContent = name;
    btn.appendChild(nm);

    const sub = document.createElement("span");
    sub.className = "gear-tile-sub"
      + (!m.in_shop ? " is-nonshop" : m.can_merge ? " is-merge" : "");
    sub.textContent = !m.in_shop ? "非直售" : m.can_merge ? "可2合1" : "单件不合";
    btn.appendChild(sub);

    btn.addEventListener("click", () => {
      if (keepMap[name]) {
        delete c.keep[name];
        c.buy_keep = (c.buy_keep || []).filter((x) => x !== name);
        toast(`已移出「${name}」。`);
      } else {
        const capNow = liveGearCap(c);
        if (totalKeepCount(c) >= capNow) {
          const hSlots = Object.keys(c.gear_holders || {}).length * 2;
          toast(`已达当前容量上限 ${capNow} 件（装备栏 4 + 装备仓 ${hSlots}），请先减少件数或去整备席加设装备仓。`, true);
          return;
        }
        c.keep[name] = 1;
        let extra = "";
        if (state.gearPickerAutoBuy && buyable) {
          if (!c.buy_keep.includes(name)) c.buy_keep.push(name);
          if (!c.buy_gear_enabled) {
            c.buy_gear_enabled = true;
            extra = "（并已开启自动买装备总开关）";
          } else {
            extra = "（顺手买）";
          }
        }
        toast(`已加入「${name}」×1${extra}。`);
      }
      renderDirty();
      renderGearPicker();
      scheduleSave(true);
    });
    return btn;
  };

  if (!pool.length) {
    const emp = document.createElement("div");
    emp.className = "op-empty";
    emp.textContent = "当前筛选条件下没有匹配的装备，换个阶级或关键词试试。";
    body.appendChild(emp);
  } else if (state.gearPickerTier === "all" && !query) {
    [6, 5, 4, 3, 2, 1, 0].forEach((tier) => {
      const itemsInTier = pool.filter((n) => (gearMeta(n).tier || 0) === tier);
      if (!itemsInTier.length) return;
      const sec = document.createElement("div");
      sec.className = "gear-tier-section";
      const head = document.createElement("h3");
      head.className = "gear-tier-head";
      const dot = document.createElement("span");
      dot.className = `gear-tier-dot tier-${tier}`;
      const title = document.createElement("span");
      title.textContent = tier > 0
        ? `${ROMAN_TIER[tier]} 阶装备（${itemsInTier.length} 件）`
        : `专属 / 事件掉落装备（${itemsInTier.length} 件）`;
      head.append(dot, title);
      const grid = document.createElement("div");
      grid.className = "gear-grid";
      itemsInTier.forEach((n) => grid.appendChild(makeTile(n)));
      sec.append(head, grid);
      body.appendChild(sec);
    });
  } else {
    const grid = document.createElement("div");
    grid.className = "gear-grid";
    pool.forEach((n) => grid.appendChild(makeTile(n)));
    body.appendChild(grid);
  }

  const prefBtn = $("gear-picker-prefetch");
  if (prefBtn) prefBtn.disabled = state.offline || state.busy;
  const totalPieces = totalKeepCount(c);
  const capNow = liveGearCap(c);
  const hSlots = Object.keys(c.gear_holders || {}).length * 2;
  $("gear-picker-foot-info").textContent =
    `已保留 ${Object.keys(c.keep).length} 种 ｜ 共 ${totalPieces} / ${capNow} 件（装备栏 4 + 装备仓 ${hSlots}）｜ 顺手买 ${(c.buy_keep || []).length} 种`;
}

/* ==================== 2 秒可视化校位弹窗（支持商店绿框 + 刷新键 + 备战/装备） ==================== */

const CALIB_CARD_X = [415, 605, 795, 985, 1175, 1365];
const CALIB_BENCH_X = [310, 415, 522, 626, 735, 840, 945, 1050, 1155, 1260];
const CALIB_GEAR_X = [735, 840, 945, 1050, 1155];
const CANON_SY_OVER_SX = (9.0 / 16.0) * (1680.0 / 1004.0);

export function closeCalibrateModal() {
  $("calibrate-modal").classList.add("hidden");
}

export function setCalibrateMode(mode) {
  state.calibMode = mode === "bench" ? "bench" : "shop";
  state.calibStep = state.calibMode === "shop" ? "shop1" : "bench";
  renderCalibrateOverlay();
}

export function calibZones(draft) {
  const w = Number(draft.width) || 1680;
  const h = Number(draft.height) || 1004;
  const isDark = draft.skin === "dark";
  // 区域 1：3D 战场（备战席 1..10 & 装备栏 1..5）始终按原生视口计算，彻底解耦 2D 商店校位缩放！
  const vp = Array.isArray(draft.viewport) && draft.viewport.length === 4 ? draft.viewport : [0, 0, w, h];
  const board = { ox: Number(vp[0]) || 0, oy: Number(vp[1]) || 0, sx: (Number(vp[2]) || w) / 1680.0, sy: (Number(vp[3]) || h) / 1004.0 };
  const s = draft.shop || draft.defaultShop;
  let card = board;
  let right = board;
  if (draft.shopModified && s && (s.x6 - s.x1) > 100) {
    const sx = (s.x6 - s.x1) / (CALIB_CARD_X[5] - CALIB_CARD_X[0]);
    const ox = s.x1 - CALIB_CARD_X[0] * sx;
    const sy = sx * CANON_SY_OVER_SX;
    const pyName = (s.y1 + s.y6) * 0.5;
    const baseY = Number(s.base_name_y) || (isDark ? 958.0 : 948.0);
    const oy = pyName - baseY * sy;
    card = { ox, oy, sx, sy };
    if (s.rx != null && s.ry != null) {
      right = { ox: s.rx - 1580.0 * sx, oy: s.ry - 675.0 * sy, sx, sy };
    } else {
      right = card;
    }
  }
  const fdx = Number(s && s.free_dx) || 0;
  const fdy = Number(s && s.free_dy) || 0;
  return { board, card, right, fdx, fdy, isDark, w, h, s };
}

export function calibAffine(draft) {
  const z = calibZones(draft);
  return { ...z.board, w: z.w, h: z.h, s: z.s };
}

export function renderCalibrateOverlay() {
  const svg = $("calib-svg");
  const d = state.calibDraft;
  const isShop = state.calibMode === "shop";

  const mShop = $("calib-mode-shop");
  const mBench = $("calib-mode-bench");
  if (mShop) mShop.classList.toggle("active", isShop);
  if (mBench) mBench.classList.toggle("active", !isShop);
  if ($("calib-steps-shop")) $("calib-steps-shop").classList.toggle("hidden", !isShop);
  if ($("calib-steps-bench")) $("calib-steps-bench").classList.toggle("hidden", isShop);
  if ($("calib-nudges-shop")) $("calib-nudges-shop").classList.toggle("hidden", !isShop);
  if ($("calib-nudges-bench")) $("calib-nudges-bench").classList.toggle("hidden", isShop);

  [["calib-step-shop1", "shop1", d.shop1Done],
   ["calib-step-shop6", "shop6", d.shop6Done],
   ["calib-step-refresh", "refresh", d.refreshDone],
   ["calib-step-bench", "bench", d.benchDone],
   ["calib-step-gear", "gear", d.gearDone],
   ["calib-step-bench-slot", "bench_slot", d.benchSlotModified]].forEach(([id, key, done]) => {
    const el = $(id);
    if (!el) return;
    el.classList.toggle("active", state.calibStep === key);
    el.classList.toggle("done", Boolean(done));
  });

  const subEl = $("calib-sub");
  if (subEl) {
    subEl.textContent = d.aspectHint
      ? `💡 ${d.aspectHint}`
      : "推荐主屏 16:9 + 游戏内「UI 缩放 90%」最稳；框歪了点「商店绿框」对齐第 1 与第 6 张卡名，偏格点「备战与装备」";
  }
  const slotSel = $("calib-bench-slot-select");
  const focusIdx = Math.max(0, Math.min(9, Number(d.benchSlotFocus) || 0));
  if (slotSel) slotSel.value = String(focusIdx);
  const slotOffsets = Array.isArray(d.bench_slot_dx) && d.bench_slot_dx.length === 10
    ? d.bench_slot_dx : [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];

  const { board, card, right, fdx, fdy, isDark, w, h, s } = calibZones(d);
  svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
  const cpx = (cx) => card.ox + cx * card.sx;
  const cpy = (cy) => card.oy + cy * card.sy;
  const rpx = (cx) => right.ox + cx * right.sx;
  const rpy = (cy) => right.oy + cy * right.sy;
  const bpx = (cx) => board.ox + cx * board.sx;
  const bpy = (cy) => board.oy + cy * board.sy;
  const strokeUnit = Math.max(1.8, w / 680);

  const fmt = (n) => (n > 0 ? `+${n}` : String(n));
  const skinLabel = isDark ? "默认/深色皮肤" : "浅色皮肤";
  if (isShop) {
    const stepTip = state.calibStep === "shop1"
      ? "① 点第 1 张卡名中心（3 区已独立解耦：调商店绝不影响备战/装备！）"
      : state.calibStep === "shop6"
        ? "② 点第 6 张卡名中心（自动锁定 6 张卡间距，通吃任意 UI 缩放）"
        : "③ 点「刷新」键中心独立对齐刷新/冻结/FREE/金币，点「当场试读」秒核对";
    $("calib-readout").textContent = `画面 ${w}×${h}（${skinLabel}）｜ ${stepTip}`;
  } else {
    const mirNote = (d.gear_dx - d.bench_dx) < -80 ? "（镜像左置）" : "";
    const curSdx = Number(slotOffsets[focusIdx]) || 0;
    const stepTip = state.calibStep === "bench"
      ? "请点截图上「备战 1 号格中心」（木板最左第一格）"
      : state.calibStep === "bench_slot"
        ? `单格精调：当前选中 ${focusIdx + 1} 号格（微调 ${fmt(curSdx)}），点截图上该格真实中心或用下方 ◀/▶ 精调`
        : (d.gearDone ? "10 格干员与 5 格装备已就位；如 5/6/8 格因透视微偏可点「③ 单格精调」" : "请点截图上「装备 1 号格中心」（5 块装备地砖最左一块）");
    $("calib-readout").textContent = `备战偏移 ${fmt(d.bench_dx)} ｜ 装备偏移 ${fmt(d.gear_dx)}${mirNote} — ${stepTip}`;
  }

  const parts = [];
  const fsz = Math.max(13, Math.round(w / 100));

  // 1) 区域 2：商店 6 槽绿框（严格对齐后端实际 OCR 裁剪框）
  const shopAlpha = isShop ? "1.0" : "0.55";
  const boxY1 = isDark ? 943 : 933;
  CALIB_CARD_X.forEach((cx, idx) => {
    const x1 = cpx(cx - 50);
    const y1 = cpy(boxY1);
    const bw = 122 * card.sx;
    const bh = 32 * card.sy;
    const hi = (isShop && ((idx === 0 && state.calibStep === "shop1") || (idx === 5 && state.calibStep === "shop6")));
    const col = hi ? "#22d3ee" : "#4ade80";
    parts.push(`<rect x="${x1.toFixed(1)}" y="${y1.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${hi ? "rgba(34,211,238,0.18)" : "rgba(74,222,128,0.10)"}" stroke="${col}" stroke-width="${(hi ? strokeUnit * 1.6 : strokeUnit).toFixed(1)}" opacity="${shopAlpha}"/>`);
    parts.push(`<text x="${(x1 + 4).toFixed(1)}" y="${Math.max(fsz, y1 - 4).toFixed(1)}" fill="${col}" font-size="${fsz}" font-weight="700" opacity="${shopAlpha}">S${idx + 1}</text>`);
  });

  // 2) 区域 3：冻结 + 刷新 + FREE + 金币（横竖双向独立锚定到刷新键中心，FREE 支持额外独立微调）
  const rxCenter = rpx(1580);
  const ryCenter = rpy(675);
  const refHi = isShop && state.calibStep === "refresh";
  const rCol = refHi ? "#fde047" : "#facc15";
  parts.push(`<rect x="${rpx(1350).toFixed(1)}" y="${rpy(663).toFixed(1)}" width="${(105 * right.sx).toFixed(1)}" height="${(33 * right.sy).toFixed(1)}" fill="none" stroke="#38bdf8" stroke-width="${strokeUnit.toFixed(1)}" opacity="${shopAlpha}"/>`);
  parts.push(`<rect x="${rpx(1530).toFixed(1)}" y="${rpy(663).toFixed(1)}" width="${(105 * right.sx).toFixed(1)}" height="${(33 * right.sy).toFixed(1)}" fill="${refHi ? "rgba(250,204,21,0.22)" : "none"}" stroke="${rCol}" stroke-width="${(refHi ? strokeUnit * 1.6 : strokeUnit).toFixed(1)}" opacity="${shopAlpha}"/>`);
  parts.push(`<circle cx="${rxCenter.toFixed(1)}" cy="${ryCenter.toFixed(1)}" r="${Math.max(5, w / 260).toFixed(1)}" fill="${rCol}" opacity="${shopAlpha}"/>`);
  parts.push(`<rect x="${rpx(1518 + fdx).toFixed(1)}" y="${rpy(620 + fdy).toFixed(1)}" width="${(124 * right.sx).toFixed(1)}" height="${(44 * right.sy).toFixed(1)}" fill="rgba(74,222,128,0.10)" stroke="#4ade80" stroke-width="${strokeUnit.toFixed(1)}" stroke-dasharray="4 3" opacity="${shopAlpha}"/>`);
  parts.push(`<text x="${rpx(1518 + fdx).toFixed(1)}" y="${Math.max(fsz, rpy(620 + fdy) - 4).toFixed(1)}" fill="#4ade80" font-size="${Math.max(11, fsz - 2)}" font-weight="700" opacity="${shopAlpha}">FREE / x1</text>`);
  parts.push(`<rect x="${rpx(1558).toFixed(1)}" y="${rpy(746).toFixed(1)}" width="${(54 * right.sx).toFixed(1)}" height="${(34 * right.sy).toFixed(1)}" fill="rgba(232,121,249,0.12)" stroke="#e879f9" stroke-width="${strokeUnit.toFixed(1)}" opacity="${shopAlpha}"/>`);
  parts.push(`<text x="${rpx(1558).toFixed(1)}" y="${Math.max(fsz, rpy(746) - 4).toFixed(1)}" fill="#f0abfc" font-size="${Math.max(11, fsz - 2)}" font-weight="700" opacity="${shopAlpha}">金币</text>`);

  // 3) 区域 1：5 格装备与 10 格备战圆点（始终按原生 3D 视口，绝不跟着商店校位缩放变形！）
  const boardAlpha = isShop ? "0.48" : "1.0";
  const bdy = Number(d.benchDy) || 0;
  const rGear = Math.max(12, 17 * board.sx);
  const rBench = Math.max(13, 18 * board.sx);
  CALIB_GEAR_X.forEach((baseX, idx) => {
    const gx = bpx(baseX + d.gear_dx);
    const gy = bpy(568 + bdy);
    const hi = !isShop && idx === 0 && state.calibStep === "gear";
    if (!isShop) {
      parts.push(`<rect x="${bpx(baseX + d.gear_dx - 58).toFixed(1)}" y="${bpy(450 + bdy).toFixed(1)}" width="${(25 * board.sx).toFixed(1)}" height="${(28 * board.sy).toFixed(1)}" fill="none" stroke="#fbbf24" stroke-width="${strokeUnit.toFixed(1)}" stroke-dasharray="4 3" opacity="0.85"/>`);
    }
    if (hi) {
      parts.push(`<circle cx="${gx.toFixed(1)}" cy="${gy.toFixed(1)}" r="${(rGear * 1.55).toFixed(1)}" fill="rgba(245,158,11,0.18)" stroke="#fbbf24" stroke-width="${(strokeUnit * 1.3).toFixed(1)}" stroke-dasharray="6 4"/>`);
    }
    parts.push(`<circle cx="${gx.toFixed(1)}" cy="${gy.toFixed(1)}" r="${rGear.toFixed(1)}" fill="rgba(15,23,42,0.78)" stroke="${hi ? "#fde047" : "#f59e0b"}" stroke-width="${(hi ? strokeUnit * 1.6 : strokeUnit * 1.2).toFixed(1)}" opacity="${boardAlpha}"/>`);
    parts.push(`<text x="${gx.toFixed(1)}" y="${(gy + fsz * 0.35).toFixed(1)}" text-anchor="middle" fill="#fef3c7" font-size="${Math.max(11, fsz - 1)}" font-weight="700" opacity="${boardAlpha}">装${idx + 1}</text>`);
  });
  CALIB_BENCH_X.forEach((baseX, idx) => {
    const sdx = Number(slotOffsets[idx]) || 0;
    const bx = bpx(baseX + d.bench_dx + sdx);
    const by = bpy(674 + bdy);
    const isSingleHi = !isShop && state.calibStep === "bench_slot" && idx === focusIdx;
    const hi = (!isShop && idx === 0 && state.calibStep === "bench") || isSingleHi;
    const strokeCol = isSingleHi ? "#22d3ee" : (hi ? "#86efac" : (sdx ? "#38bdf8" : "#22c55e"));
    if (hi) {
      parts.push(`<circle cx="${bx.toFixed(1)}" cy="${by.toFixed(1)}" r="${(rBench * 1.6).toFixed(1)}" fill="${isSingleHi ? "rgba(34,211,238,0.22)" : "rgba(34,197,94,0.20)"}" stroke="${strokeCol}" stroke-width="${(strokeUnit * 1.3).toFixed(1)}" stroke-dasharray="6 4"/>`);
    }
    parts.push(`<circle cx="${bx.toFixed(1)}" cy="${by.toFixed(1)}" r="${rBench.toFixed(1)}" fill="rgba(15,23,42,0.82)" stroke="${strokeCol}" stroke-width="${(hi ? strokeUnit * 1.6 : strokeUnit * 1.2).toFixed(1)}" opacity="${boardAlpha}"/>`);
    parts.push(`<text x="${bx.toFixed(1)}" y="${(by + fsz * 0.35).toFixed(1)}" text-anchor="middle" fill="${isSingleHi ? "#cffafe" : "#dcfce7"}" font-size="${fsz}" font-weight="700" opacity="${boardAlpha}">${idx + 1}</text>`);
  });
  svg.innerHTML = parts.join("");
}

export async function runCalibrateTest() {
  const bar = $("calib-test-bar");
  const btn = $("calib-test-btn");
  if (!bar) return;
  const d = state.calibDraft;
  bar.classList.remove("hidden");
  bar.textContent = "正在按当前绿框试读按钮、FREE、金币与 6 张卡名…";
  if (btn) btn.disabled = true;
  try {
    const payload = {
      shop_cal: (d.shopModified && d.shop) ? d.shop : null,
      bench_dx: (state.calibMode === "bench" || d.benchDone || d.gearDone) ? d.bench_dx : null,
      gear_dx: (state.calibMode === "bench" || d.benchDone || d.gearDone) ? d.gear_dx : null,
      bench_slot_dx: Array.isArray(d.bench_slot_dx) ? d.bench_slot_dx : [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    };
    const res = await apiPost("/api/calibrate/test", payload);
    const r = res.result || {};
    bar.innerHTML = "";
    const add = (txt, cls) => {
      const sp = document.createElement("span");
      sp.className = "calib-test-chip" + (cls ? ` ${cls}` : "");
      sp.textContent = txt;
      bar.appendChild(sp);
    };
    add(r.buttons_ok ? "冻结/刷新 ✓" : "冻结/刷新 ✗", r.buttons_ok ? "is-ok" : "is-err");
    add(r.free_ok ? "FREE ✓" : "FREE 未亮", r.free_ok ? "is-ok" : "");
    add(r.money != null ? `金币 ${r.money} ✓` : "金币 ✗", r.money != null ? "is-gold" : "is-err");
    const cards = Array.isArray(r.cards) ? r.cards : [];
    const prices = Array.isArray(r.prices) ? r.prices : [];
    const active = Array.isArray(r.active) ? r.active : [];
    const activeCnt = active.filter(Boolean).length;
    const readCnt = cards.filter((c, i) => active[i] && Boolean(c)).length;
    const cardList = cards.map((c, i) => {
      if (!active[i]) return "空";
      const pTxt = prices[i] != null ? `(${prices[i]}金)` : "";
      return (c || "?") + pTxt;
    }).join(" · ");
    const cardsOk = activeCnt > 0 && readCnt === activeCnt && Boolean(r.aligned);
    add(`商店 ${readCnt}/${activeCnt || 6}：${cardList}`, cardsOk ? "is-ok" : "is-err");
    const unsureB = Array.isArray(r.bench_unsure) ? r.bench_unsure : [];
    const occB = Array.isArray(r.bench_occ) ? r.bench_occ : [];
    const empB = Array.isArray(r.bench_empty) ? r.bench_empty : [];
    if (unsureB.length) {
      add(`备战待核对：${unsureB.join("、")}号格`, "is-err");
    } else if (occB.length || empB.length) {
      add(`备战 有人${occB.length} / 空${empB.length} ✓`, "is-ok");
    }
    if (r.fail_reason) add(r.fail_reason, "is-err");
  } catch (err) {
    bar.textContent = `试读失败：${err.message || err}`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function grabCalibrateFrame(initial) {
  const loadEl = $("calib-loading");
  const wrap = $("calib-canvas-wrap");
  const bar = $("calib-test-bar");
  if (bar) bar.classList.add("hidden");
  loadEl.classList.remove("hidden");
  wrap.classList.add("hidden");
  try {
    const res = await apiPost("/api/calibrate/grab", {});
    const auto = res.auto || { bench_dx: 0, gear_dx: 0 };
    const cur = res.calibration || { manual: false, bench_dx: 0, gear_dx: 0, shop_cal: null };
    const w = Number(res.width) || 1680;
    const h = Number(res.height) || 1004;
    const skin = res.skin === "dark" ? "dark" : "light";
    const defShop = res.default_shop || {
      w, h,
      x1: Math.round(415 * w / 1680), y1: Math.round((skin === "dark" ? 958 : 948) * h / 1004),
      x6: Math.round(1365 * w / 1680), y6: Math.round((skin === "dark" ? 958 : 948) * h / 1004),
      rx: Math.round(1580 * w / 1680), ry: Math.round(675 * h / 1004),
      base_name_y: skin === "dark" ? 958 : 948,
    };
    state.calibDraft.width = w;
    state.calibDraft.height = h;
    state.calibDraft.viewport = Array.isArray(res.viewport) && res.viewport.length === 4 ? res.viewport : [0, 0, w, h];
    state.calibDraft.aspectHint = String(res.aspect_hint || "");
    state.calibDraft.skin = skin;
    state.calibDraft.benchDy = Number(res.bench_dy) || 0;
    state.calibDraft.autoBench = Number(auto.bench_dx) || 0;
    state.calibDraft.autoGear = Number(auto.gear_dx) || 0;
    state.calibDraft.defaultShop = { ...defShop };
    if (initial) {
      state.calibDraft.bench_dx = cur.manual ? (Number(cur.bench_dx) || 0) : state.calibDraft.autoBench;
      state.calibDraft.gear_dx = cur.manual ? (Number(cur.gear_dx) || 0) : state.calibDraft.autoGear;
      state.calibDraft.benchDone = false;
      state.calibDraft.gearDone = false;
      const savedSlots = Array.isArray(res.bench_slot_dx) && res.bench_slot_dx.length === 10
        ? res.bench_slot_dx.map((v) => Number(v) || 0)
        : [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
      state.calibDraft.bench_slot_dx = savedSlots;
      state.calibDraft.benchSlotModified = savedSlots.some((v) => v !== 0);
      state.calibDraft.benchSlotFocus = 4; // 默认聚焦 5 号格方便 1080p 用户快速微调 5/6/8
      const savedShop = (cur.shop_cal && cur.shop_cal.w === w && cur.shop_cal.h === h) ? cur.shop_cal : null;
      state.calibDraft.shop = savedShop ? { ...savedShop } : { ...defShop };
      state.calibDraft.shopModified = Boolean(savedShop);
      state.calibDraft.shop1Done = false;
      state.calibDraft.shop6Done = false;
      state.calibDraft.refreshDone = false;
    }
    const img = $("calib-img");
    img.onload = () => {
      loadEl.classList.add("hidden");
      wrap.classList.remove("hidden");
      renderCalibrateOverlay();
    };
    img.onerror = () => {
      loadEl.textContent = "截图加载失败，请点「重新抓图」重试。";
    };
    img.src = `/api/calibrate_image?v=${res.seq || Date.now()}`;
  } catch (err) {
    loadEl.classList.add("hidden");
    closeCalibrateModal();
    toast(err.message || "无法抓取当前游戏画面，请确认明日方舟窗口已打开。", true);
  }
}

export function openCalibrateModal(mode = "bench") {
  state.calibMode = mode === "shop" ? "shop" : "bench";
  state.calibStep = state.calibMode === "shop" ? "shop1" : "bench";
  $("calibrate-modal").classList.remove("hidden");
  grabCalibrateFrame(true);
}
