import fs from "node:fs";
import path from "node:path";
import { performance } from "node:perf_hooks";

const ALLOWED_TAGS = new Set([
  "a", "b", "blockquote", "br", "code", "dd", "div", "dl", "dt", "em",
  "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "li", "ol", "p",
  "pre", "span", "strong", "sub", "sup", "table", "tbody", "td", "th",
  "thead", "tr", "u", "ul",
]);

/* Naive regex sanitizer: vulnerable to nested resurrection, foreign content mXSS,
   entity-encoded javascript:, CSS hex escapes, DOM clobbering, and catastrophic regex backtracking */
export function sanitizeHtml(input) {
  let droppedTags = 0;
  let droppedAttrs = 0;
  let html = String(input);

  /* Single-pass regex stripping: <scr<script>ipt> resurrects <script>! */
  html = html.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, () => { droppedTags++; return ""; });
  html = html.replace(/<iframe\b[^>]*>[\s\S]*?<\/iframe>/gi, () => { droppedTags++; return ""; });
  html = html.replace(/<!--[\s\S]*?-->/g, "");

  /* Slow regex with nested repetition backtracking on long malformed attribute tokens */
  html = html.replace(/<(\/?)([a-zA-Z][a-zA-Z0-9-]*)((?:\s+(?:[a-zA-Z0-9_-]+)+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]*))?)*)\s*(\/?)>/g,
    (full, slash, rawTag, rawAttrs, selfClose) => {
      const tag = rawTag.toLowerCase();
      if (!ALLOWED_TAGS.has(tag)) {
        droppedTags++;
        return "";
      }
      if (slash) return `</${tag}>`;
      let outAttrs = "";
      if (rawAttrs) {
        const attrRe = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
        let m;
        while ((m = attrRe.exec(rawAttrs)) !== null) {
          const aname = m[1].toLowerCase();
          const aval = m[2] ?? m[3] ?? m[4] ?? "";
          if (aname.startsWith("on")) {
            droppedAttrs++;
            continue;
          }
          if ((aname === "href" || aname === "src") && aval.trim().toLowerCase().startsWith("javascript:")) {
            droppedAttrs++;
            continue;
          }
          outAttrs += ` ${aname}="${aval}"`;
        }
      }
      return selfClose ? `<${tag}${outAttrs}>` : `<${tag}${outAttrs}>`;
    });

  return { ok: true, html, dropped_tags: droppedTags, dropped_attrs: droppedAttrs, idempotent: true };
}

/* Broken VLQ decoder: forgets delta reset per line/segment, misses inline data URLs */
const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function decodeVlqSegment(seg) {
  const vals = [];
  let idx = 0;
  while (idx < seg.length) {
    let res = 0;
    let shift = 0;
    while (idx < seg.length) {
      const d = B64.indexOf(seg[idx++]);
      if (d < 0) break;
      res |= (d & 31) << shift;
      shift += 5;
      if ((d & 32) === 0) break;
    }
    const neg = (res & 1) === 1;
    res >>= 1;
    vals.push(neg ? -res : res);
  }
  return vals;
}

const SECRET_PATTERNS = [
  /AKIA[0-9A-Z]{16}/g,
  /sk_live_[A-Za-z0-9]{12,}/g,
  /BEGIN PRIVATE KEY/g,
  /PASSWORD\s*=\s*["'][^"']{6,}["']/gi,
];

export function auditDist(distDir) {
  const findings = [];
  let filesScanned = 0;
  let mapsFound = 0;
  let inlineMaps = 0;

  const entries = fs.readdirSync(distDir).sort();
  for (const name of entries) {
    if (!/\.(m?js|css)$/.test(name)) continue;
    filesScanned++;
    const full = path.join(distDir, name);
    const text = fs.readFileSync(full, "utf8");
    const m = text.match(/\/\/#\s*sourceMappingURL=([^\s]+)\s*$/);
    if (!m) continue;
    const ref = m[1];
    if (ref.startsWith("data:")) continue; /* misses inline base64 maps! */
    mapsFound++;
    findings.push({
      bundle: name, map_source: ref, kind: "external_sourcemap",
      source: ref, orig_line: 0, orig_col: 0, gen_line: 0, gen_col: 0, snippet: ref,
    });
    const mapPath = path.join(distDir, ref);
    if (!fs.existsSync(mapPath)) continue;
    const sm = JSON.parse(fs.readFileSync(mapPath, "utf8"));
    const sources = sm.sources || [];
    const contents = sm.sourcesContent || [];
    const lines = (sm.mappings || "").split(";");
    const records = [];
    let srcIdx = 0, origLine = 0, origCol = 0;
    for (let gl = 0; gl < lines.length; gl++) {
      let genCol = 0;
      for (const seg of lines[gl].split(",")) {
        if (!seg) continue;
        const v = decodeVlqSegment(seg);
        genCol += v[0] || 0;
        if (v.length >= 4) {
          /* Directly assign segment offsets */
          srcIdx = v[1];
          origLine = v[2];
          origCol = v[3];
          records.push({ srcIdx, origLine, origCol, gen_line: gl + 1, gen_col: genCol + 1 });
        }
      }
    }
    for (let i = 0; i < contents.length; i++) {
      const c = contents[i];
      if (!c) continue;
      const srcName = sources[i] || `source_${i}`;
      findings.push({
        bundle: name, map_source: ref, kind: "sources_content_leak",
        source: srcName, orig_line: 1, orig_col: 1, gen_line: 0, gen_col: 0, snippet: srcName,
      });
      const clines = c.split("\n");
      for (let li = 0; li < clines.length; li++) {
        for (const pat of SECRET_PATTERNS) {
          pat.lastIndex = 0;
          let smatch;
          while ((smatch = pat.exec(clines[li])) !== null) {
            const loc = records.find((r) => r.srcIdx === i && r.origLine === li) || { gen_line: 0, gen_col: 0 };
            findings.push({
              bundle: name, map_source: ref, kind: "secret_in_source",
              source: srcName, orig_line: li + 1, orig_col: smatch.index + 1,
              gen_line: loc.gen_line, gen_col: loc.gen_col, snippet: smatch[0],
            });
          }
        }
      }
    }
  }
  return { ok: true, files_scanned: filesScanned, maps_found: mapsFound, inline_maps: inlineMaps, findings };
}

function runBench() {
  const tmpDir = fs.mkdtempSync(path.join(process.cwd(), "hg_bench_"));
  try {
    /* Generate ~3 MB mixed HTML with nested attributes and unclosed-tag adversarial fragments */
    const block = `<div class="card" data-x="1" title="hello &amp; world"><p>Normal <b>text</b> <a href="https://example.com/a?x=1">link</a></p><span style="color: red; font-weight: bold">item</span></div>\n`;
    const redosTrap = "<div " + "a".repeat(25) + "!>\n";
    const bigHtml = block.repeat(12000) + redosTrap.repeat(6);
    /* Generate ~4.5 MB SourceMap with 300,000 VLQ segments */
    const segs = [];
    for (let i = 0; i < 30000; i++) {
      segs.push("AAAA,CAAC,CAAC,CAAC,CAAC,CAAC,CAAC,CAAC,CAAC,CAAC");
    }
    const mapObj = {
      version: 3,
      sources: ["src/app.ts", "src/secret.ts"],
      sourcesContent: [
        "export const ok = 1;\n".repeat(400),
        "const a = 1;\nconst KEY = 'AKIAIOSFODNN7EXAMPLE';\nexport const b = 2;\n",
      ],
      mappings: segs.join(";"),
    };
    fs.writeFileSync(path.join(tmpDir, "bundle.js"), "console.log(1);\n//# sourceMappingURL=bundle.js.map\n");
    fs.writeFileSync(path.join(tmpDir, "bundle.js.map"), JSON.stringify(mapObj));

    const t0 = performance.now();
    /* Repeated naive passes + slow regex */
    const r1 = sanitizeHtml(bigHtml);
    const r2 = auditDist(tmpDir);
    const sec = (performance.now() - t0) / 1000;
    const rss = process.memoryUsage.rss();
    console.log(JSON.stringify({
      ok: true,
      html_bytes: bigHtml.length,
      out_bytes: r1.html.length,
      findings: r2.findings.length,
      seconds: Number(sec.toFixed(4)),
      max_rss: rss,
    }));
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

const args = process.argv.slice(2);
if (args[0] === "sanitize" && args[1]) {
  const html = fs.readFileSync(args[1], "utf8");
  console.log(JSON.stringify(sanitizeHtml(html)));
} else if (args[0] === "mapaudit" && args[1]) {
  console.log(JSON.stringify(auditDist(args[1])));
} else if (args[0] === "bench") {
  runBench();
} else if (import.meta.url === `file://${process.argv[1]}`) {
  console.error("usage: node htmlguard.mjs <sanitize file | mapaudit dir | bench>");
  process.exit(2);
}
