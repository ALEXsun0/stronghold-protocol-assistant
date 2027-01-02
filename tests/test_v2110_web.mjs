import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const controls = {};
const element = () => ({
  classList: { add() {}, remove() {}, toggle() {} }, options: [], append() {},
  appendChild(child) { this.options.push(child); },
  addEventListener(event, fn) { this[event] = fn; },
});
globalThis.window = { addEventListener() {} };
globalThis.document = {
  addEventListener(event, fn) { this[event] = fn; },
  createElement: element, querySelectorAll: () => [],
  getElementById: id => id === "toast-box" ? null : (controls[id] ||= element()),
};

// 保留真实绑定、保存、轮询、按需重画逻辑，只替换浏览器与本地服务。
const base = new URL("../web_ui/static/", import.meta.url);
const source = name => readFileSync(new URL(name, base), "utf8");
const entry = source("app.js").replaceAll('from "./', 'from "' + base.href)
  .replace(/boot\(\);\s*$/, "export { applyServerState, bindEvents };\n//# sourceURL=app.js");
const app = await import("data:text/javascript;base64," + Buffer.from(entry).toString("base64"));
const { state, registerRenderers, setServerStateHandler } = await import(new URL("state.js", base));
const board = await import(new URL("board.js", base));
setServerStateHandler(app.applyServerState);
registerRenderers({ header: board.renderHeaderAndStatus, feed: board.renderLiveFeed });
app.bindEvents();
const start = controls["select-start-hotkey"];
const stop = controls["select-stop-hotkey"];
assert.equal(start.value, "F8");
assert.equal(stop.value, "F9");
const html = source("index.html");
for (const id of ["select-start-hotkey", "select-stop-hotkey", "select-refresh-key", "select-sell-key"]) {
  assert.ok(html.includes(`<select id="${id}"`));
}
const keys = [...Array.from({ length: 12 }, (_, i) => `F${i + 1}`), "HOME", "END", "INSERT", "PAUSE", "PAGEUP", "PAGEDOWN"];
for (const select of [start, stop]) assert.deepEqual(select.options.map(o => o.value), keys);

let cfg = { slots: [3], locks: {}, targets: [], earn_targets: [], refresh_key: "Q", sell_key: "Z" };
let version = 0;
const snapshot = (overrides = {}) => ({ version: ++version, config: structuredClone(cfg), ...overrides });
const poll = data => app.applyServerState(data, { preserveConfig: true });
app.applyServerState(snapshot());
assert.equal(start.value, "F8");
assert.equal(stop.value, "F9");
let release;
let requests = 0;
let fail = false;
globalThis.fetch = async (url, options) => {
  requests++;
  assert.equal(url, "/api/config");
  if (fail) throw new Error("写入失败");
  await new Promise(resolve => { release = resolve; });
  cfg = JSON.parse(options.body).config;
  return { ok: true, json: async () => ({ ok: true, state: snapshot() }) };
};
stop.value = "F8";
await stop.change();
assert.equal(stop.value, "F9");
assert.equal(requests, 0);

// 保存中仍显示旧键，普通轮询不丢弃修改。即使其余状态完全没变，也要刷新主界面和小窗。
stop.value = "PAGEDOWN";
const saving = stop.change();
assert.ok(start.disabled && stop.disabled);
poll(snapshot());
assert.equal(controls["stop-btn"].textContent, "F9 停止");
release();
await saving;
assert.equal(controls["stop-btn"].textContent, "PAGEDOWN 停止");
assert.equal(controls["compact-stop-btn"].textContent, "PAGEDOWN 停");
assert.equal(cfg.refresh_key, "Q");
assert.equal(cfg.sell_key, "Z");
assert.equal(start.disabled, false);
assert.equal(stop.disabled, false);
assert.equal(cfg.stop_hotkey, "PAGEDOWN");
fail = true;
start.value = "HOME";
await start.change();
assert.equal(start.value, "F8");
assert.equal(state.config.start_hotkey, "F8");
assert.equal(controls["start-btn"].textContent, "F8 开始 / 暂停");
assert.equal(controls["compact-start-btn"].textContent, "F8 开始");

const stale = snapshot();
cfg.start_hotkey = "HOME";
poll(snapshot({ busy: true }));
poll(stale);
assert.ok(start.disabled && stop.disabled);
assert.equal(controls["start-btn"].textContent, "HOME 暂停");
assert.equal(controls["compact-start-btn"].textContent, "HOME 暂停");
poll(snapshot({ status: "已暂停：已按 PAGEDOWN 停止。", status_error: true }));
assert.equal(board.diagnosePause(), null);
assert.equal(start.value, "HOME");
assert.equal(state.config.start_hotkey, "HOME");
let blocked = 0;
for (const key of ["PageDown", "Home", "F8", "F9", "x"]) {
  document.keydown({ key, preventDefault() { blocked++; } });
}
assert.equal(blocked, 2);
poll(snapshot({ offline: true }));
assert.ok(controls["start-btn"].disabled);
assert.ok(controls["compact-start-btn"].disabled);
document.keydown({ key: "Home", preventDefault() { assert.fail("离线模式不拦截快捷键"); } });
assert.equal(requests, 2);
