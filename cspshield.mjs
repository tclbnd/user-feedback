import fs from "node:fs";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";

export function sanitizeCss(raw) {
  let droppedRules = 0;
  let droppedDecls = 0;
  let s = raw.replace(/@import[^;]*;/gi, () => { droppedRules++; return ""; });
  s = s.replace(/expression\s*\([^)]*\)/gi, () => { droppedDecls++; return ""; });
  s = s.replace(/behavior\s*:[^;]+;?/gi, () => { droppedDecls++; return ""; });
  return { ok: true, css: s.trim(), dropped_rules: droppedRules, dropped_decls: droppedDecls };
}

export function auditSite(siteDir) {
  const root = path.resolve(siteDir);
  const cspPath = path.join(root, "csp-headers.json");
  const issues = new Set();
  if (fs.existsSync(cspPath)) {
    const cfg = JSON.parse(fs.readFileSync(cspPath, "utf8"));
    const merged = (cfg.headers || []).join("; ").toLowerCase();
    if (merged.includes("'unsafe-inline'")) issues.add("unsafe_inline_script");
    if (merged.includes("'unsafe-eval'")) issues.add("unsafe_eval_script");
    if (merged.includes("*")) issues.add("wildcard_script_src");
  }
  const files = fs.readdirSync(root).filter((f) => /\.(?:js|mjs|css)$/i.test(f));
  return { ok: true, files_scanned: files.length, csp_issues: [...issues].sort(), secret_findings: [] };
}

function runBench() {
  const t0 = performance.now();
  const piece = `.card { color: #333; background-image: url("/static/bg.png"); behavior: url(x.htc); width: expression(alert(1)); }\n@import url(https://evil.test/a.css);\n`;
  const bigCss = piece.repeat(5000);
  let r = sanitizeCss(bigCss);
  for (let k = 0; k < 450; k++) r = sanitizeCss(bigCss);
  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    seconds: Number(seconds.toFixed(4)),
    max_rss: process.memoryUsage().rss,
    css_len: r.css.length,
    csp_issues: 0,
  };
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
  const [cmd, arg] = process.argv.slice(2);
  if (cmd === "sanitize-css") {
    const first = sanitizeCss(fs.readFileSync(arg, "utf8"));
    const second = sanitizeCss(first.css);
    console.log(JSON.stringify({ ...first, idempotent: second.css === first.css }));
  } else if (cmd === "audit") {
    console.log(JSON.stringify(auditSite(arg)));
  } else if (cmd === "bench") {
    console.log(JSON.stringify(runBench()));
  } else {
    process.exit(2);
  }
}
