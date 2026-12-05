// 面板 app.js 的运行时自检：node 真执行一遍（stub 掉 DOM/网络），顶层一抛 ReferenceError 就能抓到。
// node 语法检查（new Function）抓不到这种。用法：node tools/check_app_js.js
const fs = require("fs"), vm = require("vm");
const src = fs.readFileSync(require("path").join(__dirname, "..", "static", "app.js"), "utf8");
const noop = () => {};
const el = () => new Proxy({ style: {}, classList: { add: noop, remove: noop, contains: () => false }, innerHTML: "", textContent: "", disabled: false, value: "", onclick: null, children: [], dataset: {} }, { get: (t, k) => k in t ? t[k] : (typeof k === "string" && /^on/.test(k) ? null : (typeof k === "string" ? el() : undefined)), set: (t, k, v) => { t[k] = v; return true; } });
const ctx = { window: {}, document: { getElementById: el, querySelector: el, querySelectorAll: () => [], addEventListener: noop, body: el(), createElement: el, hidden: false, readyState: "complete" }, localStorage: { getItem: () => null, setItem: noop, removeItem: noop }, fetch: () => new Promise(() => {}), setTimeout: (f) => 0, setInterval: () => 0, clearTimeout: noop, console, JSON, Math, Number, String, Array, Object, RegExp, Date, Promise, parseInt, parseFloat, isNaN, encodeURIComponent, decodeURIComponent, alert: noop, confirm: () => false, prompt: () => null, location: { href: "", search: "", hash: "", reload: noop }, navigator: {}, URLSearchParams: class { get() { return null; } }, history: { replaceState: noop, pushState: noop }, AbortController: class { abort() {} } };
ctx.window = ctx; ctx.globalThis = ctx; ctx.self = ctx;
try { vm.createContext(ctx); vm.runInContext(src, ctx, { filename: "app.js" }); console.log("脚本执行 OK；typeof boot =", typeof ctx.boot, "typeof S =", typeof ctx.S); }
catch (e) { console.log("运行时错误:", e.name + ": " + e.message); console.log(e.stack.split("\n").slice(0, 4).join("\n")); }
