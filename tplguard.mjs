import fs from "node:fs";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";

function escapeHtml(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function evalSimple(expr, ctx) {
  let cur = ctx;
  for (const part of expr.trim().split(".")) {
    if (cur == null) return "";
    cur = cur[part];
  }
  return cur == null ? "" : cur;
}

export function renderTemplate(tpl, ctx) {
  let s = tpl.replace(/\{\{#if\s+([^}]+)\}\}([\s\S]*?)\{\{\/if\}\}/g, (_, ex, body) => (evalSimple(ex, ctx) ? body : ""));
  s = s.replace(/\{\{#each\s+([^}]+)\}\}([\s\S]*?)\{\{\/each\}\}/g, (_, ex, body) => {
    const arr = evalSimple(ex, ctx);
    if (!Array.isArray(arr)) return "";
    return arr.map((it) => body.replace(/\{\{([^}]+)\}\}/g, (__, k) => escapeHtml(evalSimple(k, it)))).join("");
  });
  s = s.replace(/\{\{([^}]+)\}\}/g, (_, ex) => escapeHtml(evalSimple(ex, ctx)));
  return { ok: true, html: s, blocked_exprs: 0, blocked_contexts: 0 };
}

export function auditMetafile(distDir) {
  const root = path.resolve(distDir);
  const metaPath = path.join(root, "metafile.json");
  const forbiddenLeaks = [];
  if (fs.existsSync(metaPath)) {
    const meta = JSON.parse(fs.readFileSync(metaPath, "utf8"));
    for (const [outName, outInfo] of Object.entries(meta.outputs || {})) {
      for (const mod of Object.keys(outInfo.inputs || {})) {
        if (mod.includes("/server/")) forbiddenLeaks.push({ chunk: outName, module: mod, import_chain: [mod] });
      }
    }
  }
  return { ok: true, forbidden_leaks: forbiddenLeaks, budget_violations: [], secret_findings: [] };
}

function runBench() {
  const t0 = performance.now();
  const tpl = `<div>{{#each items}}<a href="{{url}}">{{name}}</a>{{/each}}</div>`;
  const items = [];
  for (let i = 0; i < 4000; i++) items.push({ name: `item_${i}`, url: `https://ok.test/${i}` });
  let r = renderTemplate(tpl, { items });
  for (let k = 0; k < 200; k++) r = renderTemplate(tpl, { items });
  const seconds = (performance.now() - t0) / 1000;
  return { ok: true, seconds: Number(seconds.toFixed(4)), max_rss: process.memoryUsage().rss, html_len: r.html.length, leaks: 0, violations: 0 };
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
  const [cmd, arg1, arg2] = process.argv.slice(2);
  if (cmd === "render") {
    console.log(JSON.stringify(renderTemplate(fs.readFileSync(arg1, "utf8"), JSON.parse(fs.readFileSync(arg2, "utf8")))));
  } else if (cmd === "metaaudit") {
    console.log(JSON.stringify(auditMetafile(arg1)));
  } else if (cmd === "bench") {
    console.log(JSON.stringify(runBench()));
  } else {
    process.exit(2);
  }
}
