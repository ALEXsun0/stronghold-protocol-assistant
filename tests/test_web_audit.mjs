import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const controls = {};
function element() {
  return {
    options: [], classList: { add() {}, remove() {} }, focus() {}, append() {}, appendChild() {},
    addEventListener(event, fn) {
      this[event] = fn;
      if (this.name) controls[this.name] = this;
    },
  };
}
const modeButton = { ...element(), dataset: { mode: "mix" } };
globalThis.window = { addEventListener() {} };
globalThis.document = {
  addEventListener() {}, createElement: element,
  getElementById: id => id === "toast-box" ? null : (controls[id] ||= element()),
  querySelectorAll: selector => selector === ".mode-segment .seg-btn" ? [modeButton] : [],
};

// 仅替换自动启动入口，执行真实模块的快照处理、勾选、切模式和保存回调。
const base = new URL("../web_ui/static/", import.meta.url);
const entry = readFileSync(new URL("app.js", base), "utf8")
  .replaceAll('from "./', 'from "' + base.href)
  .replace(/boot\(\);\s*$/, "export { applyServerState, syncFromAudit, bindEvents };\n//# sourceURL=app.js");
const app = await import("data:text/javascript;base64," + Buffer.from(entry).toString("base64"));
const { state, scheduleSave, sendCommand, setServerStateHandler } = await import(new URL("state.js", base));
const targets = await import(new URL("targets.js", base));
const { renderBench } = await import(new URL("board.js", base));
setServerStateHandler(app.applyServerState);
targets.setSyncFromAuditCallback(app.syncFromAudit);
app.bindEvents();

const saves = [];
let version = 0;
let cfg = {
  slots: [6, 7, 8, 9], initial: { 9: "仇白" }, locks: {}, gear_holders: {},
  targets: [{ name: "锏", enabled: true, action: "凑精锐后卖" }], earn_targets: [],
};
const audit = { bench: [{ slot: 9, state: "occupied", name: "锏", tier: "normal" }] };
let seq = 1;
const snapshot = (overrides = {}) => ({
  boot_id: "A", version: ++version, busy: false, mode: "audit", config: structuredClone(cfg),
  audit_seq: seq, audit, ...overrides,
});
const poll = options => app.applyServerState(snapshot(options), { preserveConfig: true });
const flush = () => new Promise(resolve => setImmediate(resolve));
let release;
let delay = false;
globalThis.fetch = async (path, options) => {
  const body = JSON.parse(options.body);
  assert.ok(["/api/config", "/api/command"].includes(path));
  if (path === "/api/config") saves.push(body.config);
  cfg = body.config;
  const response = snapshot(body.mode ? { busy: true, mode: "start" } : {});
  if (delay) await new Promise(resolve => { release = resolve; });
  return { ok: true, json: async () => ({ ok: true, state: response }) };
};
function toggle(enabled) {
  targets.renderOpList("main", "targets");
  const checkbox = controls.targets_enabled_0;
  checkbox.checked = enabled;
  checkbox.change();
}

// 刷新网页时后端仍带旧盘点，严禁自动写回。
app.applyServerState(snapshot());
assert.equal(saves.length, 0);
assert.deepEqual(state.scannedBench, {});
assert.equal(state.config.initial[9], "仇白");

// 新盘点可能先到，空闲信号后到。自己的保存回包不能让新盘点失效。
poll({ busy: true });
seq++;
poll({ busy: true });
assert.equal(saves.length, 0);
poll();
await flush();
assert.equal(saves.length, 1);
assert.equal(saves[0].initial[9], "锏");
toggle(false);
assert.ok(!state.config.slots.includes(9));
toggle(true);
assert.equal(state.config.initial[9], "锏");

// 按下开始立即作废，停跑后最终格位优先，不能回填旧盘面。
const start = sendCommand("start");
assert.deepEqual(state.scannedBench, {});
assert.equal(state.saveTimer, null);
await start;
cfg.initial = { 9: "逻各斯" };
cfg.slots = [6, 7, 9];
poll({ mode: "start" });
toggle(false);
toggle(true);
modeButton.click();
await scheduleSave(true);
assert.deepEqual(saves.at(-1).initial, { 9: "逻各斯" });
assert.deepEqual(saves.at(-1).slots, [6, 7, 9]);

// 空闲点击尚未保存时有无关轮询；上次保存回包晚于下一次手动点击。
renderBench();
controls.bench_slot_7.checked = false;
controls.bench_slot_7.change();
poll();
assert.deepEqual(state.config.slots, [6, 9]);
cfg.slots.push(10);
poll();
assert.deepEqual(state.config.slots, [6, 9, 10]);
delay = true;
const oldSave = scheduleSave(true);
renderBench();
controls.bench_slot_6.checked = false;
controls.bench_slot_6.change();
release();
await oldSave;
assert.deepEqual(state.config.slots, [9, 10]);
delay = false;
await scheduleSave(true);

// 漏掉忙碌信号仍需识别盘面变化。单独改变任一字段都要丢弃旧盘点。
for (const delta of [{ slots: [6, 7, 9] }, { initial: { 9: "仇白" } },
                     { locks: { 1: "黍" } }, { gear_holders: { 2: 1 } }]) {
  seq++;
  poll();
  await flush();
  assert.equal(state.scannedBench[9].name, "锏");
  Object.assign(cfg, delta);
  poll();
  assert.deepEqual(state.scannedBench, {});
  assert.deepEqual(state.config.slots, cfg.slots);
}

// F8 快捷键没有网页启动请求；旧盘点即使跟在服务器快照里也不能复活。
seq++;
poll();
await flush();
assert.equal(state.scannedBench[9].name, "锏");
poll({ busy: true, mode: "start" });
assert.deepEqual(state.scannedBench, {});
poll({ mode: "start" });
assert.deepEqual(state.scannedBench, {});

// 等待解除旧锁的弹窗跨过了开跑时刻，之后点确认也不能再应用旧盘点。
cfg.locks = { 9: "黍" };
cfg.slots = [6, 7];
delete cfg.initial[9];
seq++;
poll();
assert.equal(typeof state.confirmResolve, "function");
const beforeLaunch = saves.length;
const strategy = sendCommand("apply_strategy", { launch: true });
assert.deepEqual(state.scannedBench, {});
state.confirmResolve(true);
await strategy;
await flush();
assert.equal(saves.length, beforeLaunch);
assert.equal(state.config.locks[9], "黍");

// 服务端会保留最近一次 mode，unlock / clear_state 自行移除持久锁并返回最新配置。
let reject = false;
const commands = [];
globalThis.fetch = async (path, options) => {
  const body = JSON.parse(options.body);
  if (path === "/api/config") saves.push(body.config);
  else commands.push(body.mode);
  if (reject) return { ok: false, json: async () => ({ ok: false, error: "写入失败" }) };
  cfg = body.config;
  for (const id of body.slots || []) delete cfg.locks[id];
  return { ok: true, json: async () => ({ ok: true, state: snapshot() }) };
};
poll({ mode: "start" });
const oldClear = targets.clearSlotsWithConfirm(["9"], [], "解除旧锁");
poll({ mode: "start", busy: true });
cfg.locks[9] = "逻各斯";
poll({ mode: "start" });
state.confirmResolve(true);
await oldClear;
assert.equal(commands.length, 0);
assert.equal(state.config.locks[9], "逻各斯");

reject = true;
const failedClear = targets.clearSlotsWithConfirm(["9"], [], "解除旧锁");
state.confirmResolve(true);
await failedClear;
assert.equal(state.config.locks[9], "逻各斯");
assert.deepEqual(commands, ["clear_state"]);
seq++;
poll();
state.confirmResolve(true);
await flush();
assert.equal(state.config.locks[9], "逻各斯");
assert.equal(saves.length, beforeLaunch);
assert.deepEqual(commands, ["clear_state", "unlock"]);
assert.deepEqual(state.scannedBench, {});

reject = false;
seq++;
poll();
state.confirmResolve(true);
await flush();
assert.equal(cfg.initial[9], "锏");
assert.equal(cfg.locks[9], undefined);
assert.ok(cfg.slots.includes(9));
assert.equal(state.scannedBench[9].name, "锏");

// 仅载入策略时盘面可能完全不变，也要阻止旧盘点回填及延迟保存。
scheduleSave();
await sendCommand("apply_strategy", { launch: false });
assert.deepEqual(state.scannedBench, {});
assert.equal(state.saveTimer, null);
toggle(false);
await scheduleSave(true);
assert.equal(cfg.initial[9], "锏");
assert.ok(cfg.slots.includes(9));

// 发出解除请求后切换策略，迟到的成功回包也不能触发旧盘点再次保存。
cfg.locks = { 9: "黍" };
cfg.slots = [6, 7];
delete cfg.initial[9];
seq++;
poll();
const beforeUnlock = saves.length;
const fetchNow = globalThis.fetch;
let releaseUnlock, releaseStrategy;
globalThis.fetch = async (path, opts) => {
  const mode = JSON.parse(opts.body).mode;
  if (mode === "apply_strategy") await new Promise(resolve => { releaseStrategy = resolve; });
  const response = await fetchNow(path, opts);
  if (mode === "unlock") await new Promise(resolve => { releaseUnlock = resolve; });
  return response;
};
state.confirmResolve(true);
await flush();
const load = sendCommand("apply_strategy", { launch: false });
releaseUnlock();
await flush();
assert.deepEqual(state.scannedBench, {});
assert.equal(saves.length, beforeUnlock);
releaseStrategy();
await load;
