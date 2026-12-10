import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";

const ALLOWED_TAGS = new Set([
  "svg", "g", "defs", "symbol", "use", "path", "circle", "ellipse", "rect",
  "line", "polyline", "polygon", "text", "tspan", "lineargradient",
  "radialgradient", "stop", "clippath", "mask",
]);

export function sanitizeSvg(input) {
  let droppedTags = 0;
  let droppedAttrs = 0;
  let s = input.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, () => {
    droppedTags++;
    return "";
  });
  // Backtracking regex on long unclosed attribute sequences
  const tagRe = /<(\/?)([a-zA-Z0-9:_-]+)((?:\s+[a-zA-Z0-9:_-]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)\s*(\/?)>/g;
  s = s.replace(tagRe, (full, close, name, attrPart, selfClose) => {
    const low = name.toLowerCase();
    if (!ALLOWED_TAGS.has(low)) {
      droppedTags++;
      return "";
    }
    if (close) return `</${name}>`;
    const attrMap = new Map();
    const attrRe = /([a-zA-Z0-9:_-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
    let m;
    while ((m = attrRe.exec(attrPart)) !== null) {
      const k = m[1].toLowerCase();
      const v = m[2] ?? m[3] ?? m[4] ?? "";
      if (k.startsWith("on")) {
        droppedAttrs++;
        continue;
      }
      if ((k === "href" || k === "xlink:href") && v.toLowerCase().startsWith("javascript:")) {
        droppedAttrs++;
        continue;
      }
      attrMap.set(k === "xlink:href" ? "href" : k, v);
    }
    const rendered = [...attrMap.entries()].map(([k, v]) => `${k === "viewbox" ? "viewBox" : k}="${v}"`).join(" ");
    return `<${name}${rendered ? " " + rendered : ""}${selfClose ? "/" : ""}>`;
  });
  return { ok: true, svg: s, dropped_tags: droppedTags, dropped_attrs: droppedAttrs };
}

export function auditBuild(distDir) {
  const root = path.resolve(distDir);
  const findings = [];
  let filesScanned = 0;
  let mapsFound = 0;
  let inlineMaps = 0;
  for (const name of fs.readdirSync(root)) {
    const full = path.join(root, name);
    if (!fs.statSync(full).isFile() || !/\.(?:js|mjs|css)$/i.test(name)) continue;
    filesScanned++;
    const text = fs.readFileSync(full, "utf8");
    const m = /\/\/#\s*sourceMappingURL=([^\s]+)/.exec(text);
    if (!m) continue;
    const ref = m[1];
    if (ref.startsWith("data:")) {
      inlineMaps++;
      continue;
    }
    mapsFound++;
    findings.push({
      bundle: name, map_source: ref, kind: "external_sourcemap",
      source: name, orig_line: 0, orig_col: 0, gen_line: 0, gen_col: 0, snippet: ref,
    });
    const mapPath = path.join(root, ref);
    if (!fs.existsSync(mapPath)) continue;
    const obj = JSON.parse(fs.readFileSync(mapPath, "utf8"));
    const sources = obj.sources || [];
    const contents = obj.sourcesContent || [];
    for (let idx = 0; idx < sources.length; idx++) {
      if (contents[idx]) {
        findings.push({
          bundle: name, map_source: ref, kind: "sources_content_leak",
          source: sources[idx], orig_line: 1, orig_col: 1, gen_line: 0, gen_col: 0,
          snippet: `bytes:${contents[idx].length}`,
        });
      }
    }
  }
  return {
    ok: true,
    files_scanned: filesScanned,
    maps_found: mapsFound,
    inline_maps: inlineMaps,
    sri_checked: 0,
    findings,
  };
}

function runBench() {
  const t0 = performance.now();
  const bait = "<path " + "a=\"1\" ".repeat(14) + "d=\"M0 0\"";
  const piece = `<svg viewBox="0 0 100 100"><g><path d="M0 0L10 10" fill="#123"/><script>x</script></g></svg>`;
  const big = bait + piece.repeat(6000);
  // Slow multi-pass regex rebuild under load
  let res = sanitizeSvg(big);
  for (let r = 0; r < 12; r++) res = sanitizeSvg(big);
  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    seconds: Number(seconds.toFixed(4)),
    max_rss: process.memoryUsage().rss,
    svg_len: res.svg.length,
    findings: 0,
  };
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
  const [cmd, arg] = process.argv.slice(2);
  if (cmd === "sanitize") {
    const raw = fs.readFileSync(arg, "utf8");
    const first = sanitizeSvg(raw);
    const second = sanitizeSvg(first.svg);
    console.log(JSON.stringify({ ...first, idempotent: second.svg === first.svg }));
  } else if (cmd === "buildaudit") {
    console.log(JSON.stringify(auditBuild(arg)));
  } else if (cmd === "bench") {
    console.log(JSON.stringify(runBench()));
  } else {
    console.error("usage: node svgshield.mjs <sanitize|buildaudit|bench> [path]");
    process.exit(2);
  }
}
