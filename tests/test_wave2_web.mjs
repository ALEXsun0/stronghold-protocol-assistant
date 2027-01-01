import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const controls = {};
const element = () => ({
  value: "",
  textContent: "",
  readOnly: false,
  _hidden: false,
  classList: {
    _set: new Set(),
    add(...cls) { cls.forEach((c) => this._set.add(c)); },
    remove(...cls) { cls.forEach((c) => this._set.delete(c)); },
    toggle(c, on) { if (on === undefined ? !this._set.has(c) : on) this._set.add(c); else this._set.delete(c); },
    contains(c) { return this._set.has(c); },
  },
  options: [],
  append() {},
  appendChild(child) { this.options.push(child); },
  addEventListener(event, fn) { this[event] = fn; },
  focus() {},
  click() { this._clicked = true; },
  remove() {},
});

let copied = "";
let createdUrl = "";
let revokedUrl = "";
globalThis.window = { addEventListener() {} };
globalThis.URL.createObjectURL = (blob) => { createdUrl = `blob:${blob.size}`; return createdUrl; };
globalThis.URL.revokeObjectURL = (u) => { revokedUrl = u; };
Object.defineProperty(globalThis, "navigator", {
  configurable: true,
  value: {
    clipboard: {
      async writeText(txt) { copied = txt; },
    },
  },
});
globalThis.document = {
  body: { appendChild() {} },
  addEventListener(event, fn) { this[event] = fn; },
  createElement: element,
  querySelectorAll: () => [],
  getElementById: (id) => (id === "toast-box" ? null : (controls[id] ||= element())),
};

const base = new URL("../web_ui/static/", import.meta.url);
const source = (name) => readFileSync(new URL(name, base), "utf8");
const html = source("index.html");
for (const id of [
  "copy-diag-btn", "export-diag-btn", "export-share-btn", "import-share-btn",
  "share-modal", "share-textarea", "share-copy-btn", "share-apply-btn",
]) {
  assert.ok(html.includes(`id="${id}"`), `index.html missing ${id}`);
}

const entry = source("app.js")
  .replaceAll('from "./', 'from "' + base.href)
  .replace(/boot\(\);\s*$/, "export { applyServerState, bindEvents };\n//# sourceURL=app.js");
const app = await import("data:text/javascript;base64," + Buffer.from(entry).toString("base64"));
const { state, registerRenderers, setServerStateHandler } = await import(new URL("state.js", base));
const board = await import(new URL("board.js", base));
setServerStateHandler(app.applyServerState);
registerRenderers({ header: board.renderHeaderAndStatus, feed: board.renderLiveFeed });
app.bindEvents();

const calls = [];
globalThis.fetch = async (url, opts) => {
  calls.push({ url, body: opts?.body || "" });
  if (url === "/api/diag/summary") {
    return { ok: true, json: async () => ({ ok: true, summary: "【卫戍小助手排障摘要】\n版本：v2.1.10" }) };
  }
  if (url === "/api/diag/bundle") {
    return {
      ok: true,
      headers: { get: (k) => (k === "X-Diag-Filename" ? "garrison_diag_test.zip" : null) },
      blob: async () => ({ size: 512 }),
    };
  }
  if (url === "/api/config/export_share") {
    const share = { schema: "garrison-share-v1", config: { strategy: "stack_999" } };
    return { ok: true, json: async () => ({ ok: true, share, text: JSON.stringify(share) }) };
  }
  if (url === "/api/config/import_share") {
    return {
      ok: true,
      json: async () => ({
        ok: true,
        report: { targets_enabled: 2, keep_total: 1 },
        state: { version: 99, config: { slots: [6], locks: { 1: "夕" }, targets: [], earn_targets: [] } },
      }),
    };
  }
  throw new Error(`unexpected fetch ${url}`);
};

// 1) 一键复制排障摘要
await controls["copy-diag-btn"].click();
assert.ok(copied.includes("卫戍小助手排障摘要"));

// 2) 一键导出脱敏排障包
await controls["export-diag-btn"].click();
assert.equal(createdUrl, "blob:512");

// 3) 导出策略配置弹窗 & 复制
await controls["export-share-btn"].click();
assert.ok(controls["share-textarea"].value.includes("garrison-share-v1"));
assert.equal(controls["share-textarea"].readOnly, true);
await controls["share-copy-btn"].click();
assert.ok(copied.includes("garrison-share-v1"));

// 4) 导入策略配置弹窗 & 提交
controls["import-share-btn"].click();
assert.equal(controls["share-textarea"].readOnly, false);
controls["share-textarea"].value = '{"schema":"garrison-share-v1","config":{"strategy":"stack_999"}}';
await controls["share-apply-btn"].click();
assert.ok(controls["share-modal"].classList.contains("hidden"));
assert.equal(calls.filter((c) => c.url === "/api/config/import_share").length, 1);

// 5) 100% UI 缩放预警在 diagnosePause 中精准呈现，且不劫持后续带 srvDiag 的无关停机
state.busy = false;
state.status = "已暂停：检测到游戏内 UI 缩放疑似为 100%";
state.statusError = true;
state.diagnosis = null;
state.readout = { ui_scale_suspected_100: true };
const diag = board.diagnosePause();
assert.ok(diag);
assert.equal(diag.title, "检测到游戏 UI 缩放疑似为 100%");
assert.ok(diag.actions.some((a) => a.label === "复制排障摘要"));

state.diagnosis = { reason: "整备区与记录不符", fatal: false };
state.status = "已暂停：整备区与记录不符";
const diagUnrelated = board.diagnosePause();
assert.equal(diagUnrelated.title, "备战区状态需要核对");
console.log("WAVE2_WEB_TESTS_OK");
