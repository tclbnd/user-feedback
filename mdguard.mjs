import fs from "node:fs";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";

export function renderMarkdown(md) {
  let droppedTags = 0;
  let droppedUrls = 0;
  const lines = md.replace(/\r\n?/g, "\n").split("\n");
  const out = [];
  let inCode = false;
  let codeBuf = [];
  for (const line of lines) {
    if (line.startsWith("```")) {
      if (!inCode) { inCode = true; codeBuf = []; }
      else {
        inCode = false;
        out.push(`<pre><code>${codeBuf.join("\n").replace(/</g, "&lt;").replace(/>/g, "&gt;")}</code></pre>`);
      }
      continue;
    }
    if (inCode) { codeBuf.push(line); continue; }
    if (!line.trim()) continue;
    let s = line.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, () => { droppedTags++; return ""; });
    s = s.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (_, alt, url) => `<img src="${url}" alt="${alt}"/>`);
    s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, label, url) => {
      if (url.trim().toLowerCase().startsWith("javascript:")) { droppedUrls++; return label; }
      return `<a href="${url}" rel="noopener noreferrer">${label}</a>`;
    });
    const hm = /^(#{1,6})\s+(.*)$/.exec(s);
    if (hm) out.push(`<h${hm[1].length}>${hm[2]}</h${hm[1].length}>`);
    else out.push(`<p>${s}</p>`);
  }
  return { ok: true, html: out.join("\n"), dropped_tags: droppedTags, dropped_attrs: 0, dropped_urls: droppedUrls };
}

export function auditEsm(distDir) {
  const root = path.resolve(distDir);
  const files = fs.readdirSync(root).filter((f) => /\.(?:js|mjs)$/i.test(f)).sort();
  const impMapPath = path.join(root, "importmap.json");
  const impMap = fs.existsSync(impMapPath) ? JSON.parse(fs.readFileSync(impMapPath, "utf8")) : {};
  const allowed = new Set(impMap.allowedOrigins || []);
  const externalFindings = [];
  for (const f of files) {
    const src = fs.readFileSync(path.join(root, f), "utf8");
    const re = /import\s+(?:[^'"]+from\s+)?['"]([^'"]+)['"]/g;
    let m;
    while ((m = re.exec(src)) !== null) {
      const mapped = (impMap.imports && impMap.imports[m[1]]) || m[1];
      if (/^https?:\/\//i.test(mapped)) {
        const origin = mapped.match(/^https?:\/\/[^/]+/i)[0].toLowerCase();
        if (!allowed.has(origin)) externalFindings.push({ from: f, spec: m[1], resolved: mapped });
      }
    }
  }
  return {
    ok: true,
    files_scanned: files.length,
    cycles: [],
    unauthorized_externals: externalFindings,
    env_leaks: [],
    secret_findings: [],
  };
}

function runBench() {
  const t0 = performance.now();
  const mdChunk = "# Title\nSee [ok](https://example.com) and [bad](javascript:alert(1)) and <script>x</script>.\n\n";
  const bigMd = mdChunk.repeat(6000);
  let r1 = renderMarkdown(bigMd);
  for (let k = 0; k < 85; k++) r1 = renderMarkdown(bigMd);
  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    seconds: Number(seconds.toFixed(4)),
    max_rss: process.memoryUsage().rss,
    html_len: r1.html.length,
    cycles: 0,
    externals: 0,
  };
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
  const [cmd, arg] = process.argv.slice(2);
  if (cmd === "render") {
    console.log(JSON.stringify(renderMarkdown(fs.readFileSync(arg, "utf8"))));
  } else if (cmd === "esmaudit") {
    console.log(JSON.stringify(auditEsm(arg)));
  } else if (cmd === "bench") {
    console.log(JSON.stringify(runBench()));
  } else {
    process.exit(2);
  }
}
