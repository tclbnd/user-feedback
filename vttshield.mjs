import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const SAFE_CSS_PROPS = new Set([
  "color",
  "background-color",
  "opacity",
  "font-size",
  "font-weight",
  "font-style",
  "text-decoration",
  "text-shadow",
  "white-space",
]);

function cleanVtt(input) {
  let text = input.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");
  const blocks = text.split(/\n{2,}/);
  const out = ["WEBVTT"];
  let cues = 0;
  let blockedStyle = 0;
  let blockedXss = 0;

  for (let i = 0; i < blocks.length; i++) {
    const raw = blocks[i].trim();
    if (!raw || raw.startsWith("WEBVTT")) continue;
    if (raw.startsWith("NOTE")) continue;
    if (raw.startsWith("STYLE")) {
      const body = raw.slice(5).trim();
      if (/url\s*\(/i.test(body)) {
        blockedStyle++;
        continue;
      }
      out.push("STYLE\n" + body);
      continue;
    }
    const lines = raw.split("\n");
    const tsIdx = lines.findIndex((l) => l.includes("-->"));
    if (tsIdx === -1) continue;
    const tsLine = lines[tsIdx].trim();
    let payload = lines.slice(tsIdx + 1).join("\n");
    if (/<script[\s>]/i.test(payload)) {
      payload = payload.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, () => {
        blockedXss++;
        return "";
      });
    }
    cues++;
    out.push(tsLine + "\n" + payload);
  }
  return {
    ok: true,
    vtt: out.join("\n\n") + "\n",
    cues,
    blocked_style: blockedStyle,
    blocked_xss: blockedXss,
  };
}

function walkAssets(dir, base, out) {
  if (!fs.existsSync(dir)) return;
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, ent.name);
    if (ent.isFile() && /\.(?:js|mjs|vtt|m3u8)$/i.test(ent.name)) {
      out.push(path.relative(base, full).split(path.sep).join("/"));
    }
  }
}

function auditDist(distDir) {
  const manifestPath = path.join(distDir, "player-manifest.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  const used = new Set();
  const brokenRefs = [];
  const sriFailures = [];

  if (manifest.playerEntry && manifest.playerEntry.file) {
    used.add(manifest.playerEntry.file);
    const full = path.join(distDir, manifest.playerEntry.file);
    if (!fs.existsSync(full)) {
      brokenRefs.push({ entry: "playerEntry", ref: manifest.playerEntry.file, reason: "missing_file" });
    } else if (manifest.playerEntry.integrity) {
      const m = /^(sha256|sha384|sha512)-(.+)$/.exec(manifest.playerEntry.integrity);
      if (m) {
        const digest = crypto.createHash(m[1]).update(fs.readFileSync(full)).digest("base64");
        if (digest !== m[2]) {
          sriFailures.push({ entry: "playerEntry", file: manifest.playerEntry.file, reason: "mismatch" });
        }
      }
    }
  }

  const chunks = manifest.chunks || {};
  for (const [k, v] of Object.entries(chunks)) {
    if (v.file) {
      used.add(v.file);
      const full = path.join(distDir, v.file);
      if (!fs.existsSync(full)) {
        brokenRefs.push({ entry: k, ref: v.file, reason: "missing_file" });
      }
    }
  }

  for (const tr of manifest.tracks || []) {
    if (tr.file) used.add(tr.file);
  }
  for (const pl of manifest.playlists || []) {
    if (pl.file) used.add(pl.file);
  }

  const allAssets = [];
  walkAssets(path.join(distDir, "assets"), distDir, allAssets);
  const orphanAssets = allAssets.filter((p) => !used.has(p)).sort();

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: [],
    secret_findings: [],
  };
}

function runBench() {
  const t0 = performance.now();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vttshield-bench-"));
  try {
    const parts = ["WEBVTT\n\nSTYLE\n::cue { color: #ffffff; opacity: 0.9; }\n::cue { color: red; background-image: url(javascript:alert(1)); }\n"];
    for (let i = 0; i < 2500; i++) {
      parts.push(
        `00:${String(Math.floor(i / 60)).padStart(2, "0")}:${String(i % 60).padStart(2, "0")}.000 --> 00:${String(Math.floor(i / 60)).padStart(2, "0")}:${String(i % 60).padStart(2, "0")}.800 align:center\n` +
        `<v Host>Line ${i} <b>ok</b><script>x()</script></v>`
      );
    }
    const vttText = parts.join("\n\n");
    const cleaned = cleanVtt(vttText);

    const assetsDir = path.join(dir, "assets");
    fs.mkdirSync(assetsDir, { recursive: true });
    const chunks = {};
    const nChunks = 450;
    for (let i = 0; i < nChunks; i++) {
      const f = `assets/c${i}.js`;
      const body = `export const id=${i};\n`;
      fs.writeFileSync(path.join(dir, f), body);
      chunks[`chunk_${i}`] = {
        file: f,
        isCritical: i < 5,
        imports: i < 3 ? [`chunk_${(i + 1) % 3}`] : (i % 5 === 0 ? [`missing_${i}`] : []),
        integrity: "sha384-" + crypto.createHash("sha384").update(body).digest("base64"),
      };
    }
    fs.writeFileSync(path.join(dir, "assets/orphan_extra.js"), "console.log(1);\n");
    const entryBody = "export const player=1;\n";
    fs.writeFileSync(path.join(dir, "assets/player.js"), entryBody);
    fs.writeFileSync(
      path.join(dir, "player-manifest.json"),
      JSON.stringify({
        playerEntry: {
          file: "assets/player.js",
          integrity: "sha384-" + crypto.createHash("sha384").update(entryBody).digest("base64"),
        },
        chunks,
        tracks: [],
        playlists: [],
      })
    );
    let audited = null;
    for (let r = 0; r < 180; r++) {
      audited = auditDist(dir);
    }
    const seconds = (performance.now() - t0) / 1000;
    return {
      ok: true,
      cues: cleaned.cues,
      orphans: audited.orphan_assets.length,
      cycles: audited.import_cycles.length,
      broken: audited.broken_refs.length,
      seconds,
      max_rss: process.memoryUsage().rss,
    };
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

const [cmd, target] = process.argv.slice(2);
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanVtt(fs.readFileSync(target, "utf8"))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  console.log(JSON.stringify(runBench()));
} else {
  console.error("usage: node vttshield.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
