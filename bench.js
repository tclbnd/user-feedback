// 基准负载：400 KiB 级多 Chunk 产物（含分段索引映射与内联映射）加批量文档与长串。
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { auditBuild } from "./trace.js";
import { normalizeDoc } from "./docnorm.js";

const CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function vlq(number) {
  let value = number < 0 ? (-number << 1) | 1 : number << 1;
  let out = "";
  do {
    let digit = value & 31;
    value >>>= 5;
    if (value > 0) digit |= 32;
    out += CHARS[digit];
  } while (value > 0);
  return out;
}

// lines: [[genCol, srcIdx, origLine, origCol, nameIdx?], ...]，全部 0 基绝对值。
function encodeMappings(lines) {
  let prevSrc = 0;
  let prevOrigLine = 0;
  let prevOrigCol = 0;
  let prevName = 0;
  const rows = [];
  for (const line of lines) {
    let prevGenCol = 0;
    const segs = [];
    for (const seg of line) {
      let text = vlq(seg[0] - prevGenCol) + vlq(seg[1] - prevSrc) + vlq(seg[2] - prevOrigLine) + vlq(seg[3] - prevOrigCol);
      prevGenCol = seg[0];
      prevSrc = seg[1];
      prevOrigLine = seg[2];
      prevOrigCol = seg[3];
      if (seg.length > 4) {
        text += vlq(seg[4] - prevName);
        prevName = seg[4];
      }
      segs.push(text);
    }
    rows.push(segs.join(","));
  }
  return rows.join(";");
}

function mainChunk(lineCount) {
  const lines = [];
  const mapping = [];
  for (let i = 0; i < lineCount; i += 1) {
    const marked = i % 2 === 0;
    const body = marked
      ? `var _q${i}=w(${i}),_r${i}=cfg("CFG_TOKEN_K${i}"),_s${i}=z(${i});`
      : `var _q${i}=w(${i}),_r${i}=plain(${i}),_s${i}=z(${i});`;
    lines.push(body.padEnd(100, "/") + (marked ? "" : ""));
    const srcIdx = i % 3;
    const origLine = (i * 2) % 500;
    mapping.push([
      [0, srcIdx, origLine, 0, i % 4],
      [20, srcIdx, origLine, 8],
      [60, srcIdx, origLine, 24, (i + 1) % 4],
    ]);
  }
  return { text: `${lines.join("\n")}\n`, mappings: encodeMappings(mapping) };
}

function sectionChunk(lineCount) {
  const lines = [];
  for (let i = 0; i < lineCount; i += 1) {
    const marked = i % 2 === 0;
    lines.push((marked
      ? `s${i}=key("INTERNAL_KEY_S${i}"),t${i}=q(${i});`
      : `s${i}=norm(${i}),t${i}=q(${i});`).padEnd(90, "/"));
  }
  const half = Math.floor(lineCount / 2);
  const rowsOf = (count, srcIdx) => {
    const rows = [];
    for (let i = 0; i < count; i += 1) {
      rows.push([[0, srcIdx, i % 120, 0], [30, srcIdx, i % 120, 12]]);
    }
    return rows;
  };
  return {
    text: `${lines.join("\n")}\n`,
    map: {
      version: 3,
      sections: [
        { offset: { line: 0, column: 0 }, map: { version: 3, sourceRoot: "webpack://app/src", sources: ["head.ts", "mid.ts"], names: ["key", "q"], mappings: encodeMappings(rowsOf(half, 0)) } },
        { offset: { line: half, column: 0 }, map: { version: 3, sourceRoot: "webpack://app/src", sources: ["tail.ts"], names: ["key"], mappings: encodeMappings(rowsOf(lineCount - half, 0)) } },
      ],
    },
  };
}

function inlineChunk(lineCount) {
  const lines = [];
  const mapping = [];
  for (let i = 0; i < lineCount; i += 1) {
    lines.push((i % 2 === 0
      ? `u${i}=ep("PRIVATE_ENDPOINT_U${i}");`
      : `u${i}=ep(${i});`).padEnd(80, "/"));
    mapping.push([[0, 0, i % 60, 0], [24, 0, i % 60, 6]]);
  }
  const map = {
    version: 3,
    sourceRoot: "../packages/edge/",
    sources: ["./routes/edge.ts"],
    names: ["ep"],
    mappings: encodeMappings(mapping),
  };
  const payload = Buffer.from(JSON.stringify(map), "utf8").toString("base64");
  return { text: `${lines.join("\n")}\n//# sourceMappingURL=data:application/json;charset=utf-8;base64,${payload}\n` };
}

function sampleDocs(count) {
  const docs = [];
  for (let i = 0; i < count; i += 1) {
    docs.push(
      `<p class="lead" style="color: #112233; font-weight: bold">item ${i} &amp; more`
      + `<a href="https://docs.example/p/${i}?v=1&amp;t=2" target="_blank" rel="noopener">link</a>`
      + `<a href="&#106;&#97;&#118;&#97;&#115;&#99;&#114;&#105;&#112;&#116;:go(${i})" onclick=go(${i})>x</a>`
      + `<span id=raw title=plain${i} style="background: u\\72l(/img/${i}.png)">y</span>`
      + `<ul><li><code>&lt;b&gt;${i}&lt;/b&gt;</code></li><li>tail</li></ul>`
      + `<script>steal(${i})</script><svg viewBox="0 0 8 8"><path d="M0 0h8v8H0z" fill="#abc"/></svg>`
      + `<div><section><p>wrapped ${i}</p></section></div></p>`.repeat(2),
    );
  }
  docs.push(`${"<ul><li>".repeat(300)}deep leaf${"</li></ul>".repeat(300)}`);
  return docs;
}

function longTrap(bytes) {
  const unit = `<span class="c" data-x=${"a".repeat(20)} <!- y -></span>`;
  return `<p class="ok">head</p>${unit.repeat(Math.ceil(bytes / unit.length))}<p class="ok">tail</p>`;
}

export function makeWorkload(dir) {
  const main = mainChunk(4600);
  fs.writeFileSync(path.join(dir, "app.a81f3c.js"), `${main.text}//# sourceMappingURL=app.a81f3c%20v2.js.map?build=71\n`);
  fs.writeFileSync(path.join(dir, "app.a81f3c v2.js.map"), JSON.stringify({
    version: 3,
    sourceRoot: "webpack://app/./src/",
    sources: ["core/boot.ts", "core/../shared/cfg.ts", "ui/panel.ts"],
    names: ["cfg", "w", "z", "panel"],
    sourcesContent: ["// boot\n", "// cfg\n", "// panel\n"],
    mappings: main.mappings,
  }));
  const section = sectionChunk(400);
  fs.writeFileSync(path.join(dir, "vendor.5d2e11.js"), `${section.text}//# sourceMappingURL=vendor.5d2e11.js.map\n`);
  fs.writeFileSync(path.join(dir, "vendor.5d2e11.js.map"), JSON.stringify(section.map));
  const inline = inlineChunk(150);
  fs.writeFileSync(path.join(dir, "edge.90ab77.mjs"), inline.text);
  const bytes = ["app.a81f3c.js", "vendor.5d2e11.js", "edge.90ab77.mjs"]
    .reduce((sum, f) => sum + fs.statSync(path.join(dir, f)).size, 0);
  const good = `sha384-${crypto.createHash("sha384").update(fs.readFileSync(path.join(dir, "app.a81f3c.js"))).digest("base64")}`;
  fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({
    mode: "production",
    chunks: [
      { file: "app.a81f3c.js", integrity: good },
      { file: "vendor.5d2e11.js", integrity: "sha384-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" },
      { file: "legacy.11aa22.js", integrity: good },
    ],
    "env-allowlist": ["PUBLIC_API_BASE", "NEXT_PUBLIC_CDN", "INTERNAL_KEY_SIGNING", "PRIVATE_ENDPOINT_EDGE"],
  }));
  return { docs: sampleDocs(200), trap: longTrap(40960), bytes };
}

export function runBench() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "maptrace-bench-"));
  try {
    const work = makeWorkload(dir);
    const started = process.hrtime.bigint();
    const audit = auditBuild(dir);
    let outputBytes = 0;
    for (const doc of work.docs) outputBytes += normalizeDoc(doc).html.length;
    const trap = normalizeDoc(work.trap);
    outputBytes += trap.html.length;
    const seconds = Number(process.hrtime.bigint() - started) / 1e9;
    return {
      ok: true,
      seconds: Number(seconds.toFixed(4)),
      chunkBytes: work.bytes,
      chunks: audit.chunks,
      traces: audit.traces.length,
      issues: audit.issues.length,
      docs: work.docs.length + 1,
      outputBytes,
      maxRssMiB: Number((process.memoryUsage().rss / 1048576).toFixed(1)),
    };
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
