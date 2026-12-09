import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

/* ============================== 常量 ============================== */

const DEFAULT_DENIED_LICENSES = ["AGPL-3.0", "GPL-3.0-only", "WTFPL"];
const ALLOWED_PURL_TYPES = new Set(["npm", "pypi", "maven", "cargo", "golang", "oci", "generic"]);
const FLOAT_VERSIONS = new Set(["latest", "*", "main", "master", "head"]);
const STRONG_HASH_LEN = { sha256: 64, sha384: 96, sha512: 128 };
const ASSET_EXTS = new Set([".js", ".mjs", ".json", ".spdx", ".cdx", ".map"]);
const SOURCE_SCAN_EXTS = new Set([".js", ".mjs"]);

const PURL_RE = /^pkg:([a-z]+)\/([^@\s]+?)@([^\s?#]+)$/;
const CTRL_RE = /[\u0000-\u001f\u007f]/;
const HEX_RE = /^[0-9a-f]+$/i;
const SRI_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/=]+)$/;
const SPDX_SPLIT_RE = /[\s()]+|\b(?:AND|OR|WITH)\b/;
const SOURCEMAP_RE = /\/\/[#@]\s*sourceMappingURL=(\S+)\s*$/gm;

/* ====================== 安全公网 HTTPS URL 判定 ====================== */

function isBlockedIPv4(host) {
  const parts = host.split(".");
  if (parts.length !== 4) return false;
  const octets = [];
  for (const p of parts) {
    if (!/^\d{1,3}$/.test(p)) return false;
    const n = Number(p);
    if (n > 255) return false;
    octets.push(n);
  }
  const [a, b] = octets;
  if (a === 0) return true;                 // 0.0.0.0/8 含 0.0.0.0
  if (a === 10) return true;                // 10.*
  if (a === 127) return true;               // 127.*
  if (a === 169 && b === 254) return true;  // 169.254.* 云元数据
  if (a === 192 && b === 168) return true;  // 192.168.*
  if (a === 172 && b >= 16 && b <= 31) return true; // 172.16-31.*
  return false;
}

function isBlockedIPv6(host) {
  // host 形如 "[::1]"，URL.hostname 自带方括号
  const ip = host.slice(1, -1).toLowerCase();
  if (ip === "::1") return true;
  if (ip.startsWith("fc") || ip.startsWith("fd")) return true;       // fc00::/7
  if (ip.startsWith("fe") && "89ab".includes(ip[2] || "")) return true; // fe80::/10
  return false;
}

function isSafeHttpsUrl(u) {
  if (typeof u !== "string" || u.length === 0) return false;
  // 控制字符、反斜杠、@ 凭据欺骗段一律拒绝
  if (CTRL_RE.test(u) || u.includes("\\") || u.includes("@")) return false;
  if (!u.startsWith("https://")) return false; // 拦截 http/file/ftp/gopher/data/javascript/协议相对地址
  const rest = u.slice(8);
  if (rest.length === 0 || rest.startsWith("/") || rest.includes("//")) return false;
  let url;
  try {
    url = new URL(u);
  } catch {
    return false;
  }
  if (url.protocol !== "https:" || url.username !== "" || url.password !== "") return false;
  const host = url.hostname;
  if (!host) return false;
  const lower = host.toLowerCase();
  if (lower === "localhost" || lower.endsWith(".local") || lower.endsWith(".internal")) return false;
  if (lower.startsWith("[")) return !isBlockedIPv6(lower);
  if (isBlockedIPv4(lower)) return false;
  return true;
}

/* ========================= 有向图简单环枚举 ========================= */

function findSimpleCycles(adjacency, nodes) {
  const cycles = [];
  const seenKeys = new Set();
  const onPath = new Set();
  const stack = [];

  const dfs = (start, u) => {
    const neighbors = adjacency.get(u);
    if (!neighbors) return;
    for (const v of neighbors) {
      if (String(v) < String(start)) continue; // 只走不小于起点的节点，保证每环按最小键旋转唯一
      if (v === start) {
        // stack 已含起点与路径，追加起点闭合收尾
        const cyc = stack.concat([start]);
        const key = cyc.join("\u0000");
        if (!seenKeys.has(key)) {
          seenKeys.add(key);
          cycles.push(cyc);
        }
      } else if (!onPath.has(v)) {
        onPath.add(v);
        stack.push(v);
        dfs(start, v);
        stack.pop();
        onPath.delete(v);
      }
    }
  };

  for (const s of nodes) {
    onPath.clear();
    stack.length = 0;
    onPath.add(s);
    stack.push(s);
    dfs(s, s);
  }

  cycles.sort((a, b) => {
    const n = Math.min(a.length, b.length);
    for (let i = 0; i < n; i++) {
      const x = String(a[i]);
      const y = String(b[i]);
      if (x < y) return -1;
      if (x > y) return 1;
    }
    return a.length - b.length;
  });
  return cycles; // 环路径已在入栈时闭合收尾
}

/* ============================== clean ============================== */

function cleanSbom(rawInput) {
  const raw = rawInput || {};
  const sbom = JSON.parse(JSON.stringify(raw));
  const components = Array.isArray(sbom.components) ? sbom.components : [];
  const dependencies = Array.isArray(sbom.dependencies) ? sbom.dependencies : [];
  const deniedList = Array.isArray(sbom.deniedLicenses) && sbom.deniedLicenses.length
    ? sbom.deniedLicenses
    : DEFAULT_DENIED_LICENSES;
  const denied = new Set(deniedList.map((x) => String(x).toUpperCase()));

  const violations = new Set();
  let blockedSsrf = 0;
  let blockedPurl = 0;
  let blockedLicense = 0;

  for (const comp of components) {
    if (!comp || typeof comp !== "object") continue;
    const ref = comp.bomRef;
    const tag = (suffix) => violations.add(`comp:${ref}:${suffix}`);

    /* ---- PURL 抗伪造 ---- */
    if (comp.purl !== undefined) {
      const purl = comp.purl;
      const m = typeof purl === "string" ? PURL_RE.exec(purl) : null;
      const floatBad = m ? FLOAT_VERSIONS.has(m[3].toLowerCase()) : false;
      if (!m || !ALLOWED_PURL_TYPES.has(m[1]) || floatBad ||
          purl.includes("..") || purl.includes("\\") || CTRL_RE.test(purl)) {
        delete comp.purl;
        blockedPurl += 1;
        tag("invalid_purl");
      }
    }

    /* ---- 强摘要校验 ---- */
    let hasStrong = false;
    if (Array.isArray(comp.hashes)) {
      for (const h of comp.hashes) {
        if (!h || typeof h.alg !== "string" || typeof h.content !== "string") continue;
        const norm = h.alg.toLowerCase().replace(/-/g, "");
        const need = STRONG_HASH_LEN[norm];
        if (need && h.content.length === need && HEX_RE.test(h.content)) {
          hasStrong = true;
          break;
        }
      }
    }
    if (!hasStrong) {
      comp.weakHash = true;
      blockedPurl += 1;
      tag("weak_or_missing_hash");
    }

    /* ---- 下载地址 SSRF ---- */
    if (comp.downloadUrl !== undefined && !isSafeHttpsUrl(comp.downloadUrl)) {
      delete comp.downloadUrl;
      blockedSsrf += 1;
      tag("unsafe_download_url");
    }

    /* ---- 外部引用 SSRF ---- */
    if (Array.isArray(comp.externalRefs)) {
      let removed = 0;
      comp.externalRefs = comp.externalRefs.filter((refItem) => {
        if (refItem && isSafeHttpsUrl(refItem.url)) return true;
        removed += 1;
        return false;
      });
      if (removed > 0) {
        blockedSsrf += removed;
        tag("unsafe_ext_ref");
      }
    }

    /* ---- 许可证合规 ---- */
    const lic = comp.license;
    let licenseBad = false;
    if (typeof lic !== "string" || lic.trim() === "") {
      licenseBad = true;
    } else {
      const trimmed = lic.trim().toUpperCase();
      if (trimmed === "UNKNOWN" || trimmed === "NOASSERTION") {
        licenseBad = true;
      } else {
        const tokens = lic.split(SPDX_SPLIT_RE).filter(Boolean);
        for (const t of tokens) {
          if (denied.has(t.toUpperCase())) {
            licenseBad = true;
            break;
          }
        }
      }
    }
    if (licenseBad) {
      comp.licenseBlocked = true;
      blockedLicense += 1;
      tag("denied_license");
    }
  }

  /* ---- 依赖图：悬空引用 + 循环依赖 ---- */
  const refSet = new Set();
  for (const c of components) {
    if (c && typeof c === "object") refSet.add(c.bomRef);
  }
  const missing = new Set();
  const adjacency = new Map();
  for (const c of components) {
    if (c && typeof c === "object") adjacency.set(c.bomRef, new Set());
  }
  for (const dep of dependencies) {
    if (!dep || typeof dep !== "object") continue;
    if (!refSet.has(dep.ref)) missing.add(dep.ref);
    const deps = Array.isArray(dep.dependsOn) ? dep.dependsOn : [];
    for (const d of deps) {
      if (!refSet.has(d)) {
        missing.add(d);
        continue;
      }
      if (refSet.has(dep.ref)) adjacency.get(dep.ref).add(d);
    }
  }
  const nodeList = [...adjacency.keys()].sort((a, b) =>
    String(a) < String(b) ? -1 : String(a) > String(b) ? 1 : 0);
  const depCycles = findSimpleCycles(adjacency, nodeList);

  return {
    ok: true,
    sbom,
    sbom_violations: [...violations].sort(),
    blocked_ssrf: blockedSsrf,
    blocked_purl: blockedPurl,
    blocked_license: blockedLicense,
    dep_cycles: depCycles,
    missing_deps: [...missing].map(String).sort(),
  };
}

/* ============================== audit ============================== */

function walkFiles(dir) {
  const out = [];
  const stack = [dir];
  while (stack.length) {
    const cur = stack.pop();
    let entries;
    try {
      entries = fs.readdirSync(cur, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const e of entries) {
      const full = path.join(cur, e.name);
      if (e.isDirectory()) stack.push(full);
      else if (e.isFile()) out.push(full);
    }
  }
  return out;
}

function toPosixRelative(root, full) {
  return path.relative(root, full).split(path.sep).join("/");
}

/* ---------- Source Map：VLQ 解码 + 凭据溯源 ---------- */

const B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_INDEX = new Int8Array(256).fill(-1);
for (let i = 0; i < B64_CHARS.length; i++) B64_INDEX[B64_CHARS.charCodeAt(i)] = i;

function decodeVlq(segment) {
  const values = [];
  let shift = 0;
  let value = 0;
  for (let i = 0; i < segment.length; i++) {
    const digit = B64_INDEX[segment.charCodeAt(i)];
    if (digit < 0) return values;
    value += (digit & 31) << shift;
    if (digit & 32) {
      shift += 5;
    } else {
      const negative = value & 1;
      value >>= 1;
      values.push(negative ? -value : value);
      value = 0;
      shift = 0;
    }
  }
  return values;
}

function parseMappings(mappings) {
  const candidates = [];
  if (typeof mappings !== "string" || mappings.length === 0) return candidates;
  const lines = mappings.split(";");
  for (let genLine = 0; genLine < lines.length; genLine++) {
    const line = lines[genLine];
    if (line.length === 0) continue;
    let genCol = 0;
    let srcIdx = 0;
    let origLine = 0;
    let origCol = 0;
    const segments = line.split(",");
    for (const seg of segments) {
      if (seg.length === 0) continue;
      const vals = decodeVlq(seg);
      if (vals.length === 0) continue;
      genCol += vals[0];
      if (vals.length >= 4) {
        srcIdx += vals[1];
        origLine += vals[2];
        origCol += vals[3];
        candidates.push({ genLine, genCol, srcIdx, origLine, origCol });
      }
    }
  }
  return candidates;
}

function scanSecretKinds(line) {
  const kinds = new Set();
  if (/\b(?:AKIA|ASIA)[A-Z0-9]{16}\b/.test(line)) kinds.add("aws_key");
  if (/\bgh[pousr]_[A-Za-z0-9]{36}\b/.test(line)) kinds.add("github_token");
  if (/\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{24,}\b/.test(line)) kinds.add("stripe_key");
  if (/-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----/.test(line)) kinds.add("private_key");
  return kinds;
}

function posixJoinPath(root, p) {
  const joined = path.posix.join(root || "", p || "");
  return joined === "" ? "." : joined;
}

function extractSecretsFromMap(mapText, mapFilePath, genFileRel, findings) {
  let map;
  try {
    map = JSON.parse(mapText);
  } catch {
    return;
  }
  const units = [];
  if (map && Array.isArray(map.sections)) {
    for (const sec of map.sections) {
      if (!sec || !sec.map) continue;
      const offset = sec.offset || {};
      units.push({
        mapObj: sec.map,
        offLine: Number(offset.line) || 0,
        offCol: Number(offset.column) || 0,
      });
    }
  } else if (map && typeof map === "object") {
    units.push({ mapObj: map, offLine: 0, offCol: 0 });
  }

  const mapDir = path.dirname(mapFilePath);

  for (const { mapObj: m, offLine, offCol } of units) {
    const rawCandidates = parseMappings(m.mappings);
    const candidates = rawCandidates.map((c) => ({
      genLine: c.genLine + offLine,
      genCol: c.genCol + (c.genLine === 0 ? offCol : 0),
      srcIdx: c.srcIdx,
      origLine: c.origLine,
      origCol: c.origCol,
    }));
    const sources = Array.isArray(m.sources) ? m.sources : [];
    const bySource = new Map();
    for (const c of candidates) {
      if (c.srcIdx < 0 || c.srcIdx >= sources.length) continue;
      let list = bySource.get(c.srcIdx);
      if (!list) {
        list = [];
        bySource.set(c.srcIdx, list);
      }
      list.push(c);
    }

    for (const [idx, cands] of bySource) {
      const sourceName = typeof sources[idx] === "string" ? sources[idx] : "";
      const origSource = posixJoinPath(m.sourceRoot || "", sourceName);
      let content;
      if (Array.isArray(m.sourcesContent) && typeof m.sourcesContent[idx] === "string") {
        content = m.sourcesContent[idx];
      } else {
        try {
          content = fs.readFileSync(path.resolve(mapDir, origSource), "utf8");
        } catch {
          content = null;
        }
      }
      if (typeof content !== "string") continue;

      const srcLines = content.split(/\r?\n/);
      for (let li = 0; li < srcLines.length; li++) {
        const kinds = scanSecretKinds(srcLines[li]);
        if (kinds.size === 0) continue;
        let best = null;
        for (const c of cands) {
          if (c.origLine !== li) continue;
          if (!best ||
              c.genCol < best.genCol ||
              (c.genCol === best.genCol && c.genLine < best.genLine)) {
            best = c;
          }
        }
        if (!best) continue;
        for (const kind of kinds) {
          findings.push({
            gen_file: genFileRel,
            gen_line: best.genLine + 1,
            gen_col: best.genCol + 1,
            orig_source: origSource,
            orig_line: li + 1,
            kind,
          });
        }
      }
    }
  }
}

function auditDist(distDir) {
  const manifestPath = path.join(distDir, "release-sbom-manifest.json");
  let manifest = {};
  if (fs.existsSync(manifestPath)) {
    try {
      manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
    } catch {
      manifest = {};
    }
  }
  const artifacts = (manifest && typeof manifest.artifacts === "object" && manifest.artifacts) || {};
  const entrypoint = manifest.entrypoint || null;

  /* ---- 引用集合 ---- */
  const referenced = new Set();
  if (entrypoint && typeof entrypoint.file === "string") referenced.add(entrypoint.file);
  if (typeof manifest.sbomFile === "string") referenced.add(manifest.sbomFile);
  for (const v of Object.values(artifacts)) {
    if (v && typeof v.file === "string") referenced.add(v.file);
  }

  /* ---- orphan_assets：递归扫描 assets/ ---- */
  const assetsDir = path.join(distDir, "assets");
  const orphanAssets = [];
  for (const full of walkFiles(assetsDir)) {
    if (!ASSET_EXTS.has(path.extname(full))) continue;
    const rel = toPosixRelative(distDir, full);
    if (!referenced.has(rel)) orphanAssets.push(rel);
  }
  orphanAssets.sort();

  /* ---- broken_refs + sri_failures ---- */
  const brokenKeys = new Set();
  const brokenRefs = [];
  const addBroken = (entry, ref, reason) => {
    const key = `${entry}\u0000${ref}\u0000${reason}`;
    if (brokenKeys.has(key)) return;
    brokenKeys.add(key);
    brokenRefs.push({ entry, ref, reason });
  };

  const sriKeys = new Set();
  const sriFailures = [];
  const addSri = (entry, file, reason) => {
    const key = `${entry}\u0000${reason}`;
    if (sriKeys.has(key)) return;
    sriKeys.add(key);
    sriFailures.push({ entry, file, reason });
  };

  const checkEntry = (id, file, integrity, requireStrong) => {
    if (typeof file !== "string" || file === "") return;
    const fp = path.join(distDir, file);
    if (!fs.existsSync(fp)) {
      addBroken(id, file, "missing_file");
      return;
    }
    const m = typeof integrity === "string" ? SRI_RE.exec(integrity) : null;
    if (m) {
      const got = crypto.createHash(m[1]).update(fs.readFileSync(fp)).digest("base64");
      if (got !== m[2]) addSri(id, file, "mismatch");
    }
    if (requireStrong) {
      const strong = m && (m[1] === "sha384" || m[1] === "sha512");
      if (!strong) addSri(id, file, "weak_or_missing_sri");
    }
  };

  checkEntry("entrypoint", entrypoint && entrypoint.file, entrypoint && entrypoint.integrity, true);
  if (typeof manifest.sbomFile === "string") {
    if (!fs.existsSync(path.join(distDir, manifest.sbomFile))) {
      addBroken("sbomFile", manifest.sbomFile, "missing_file");
    }
  }
  for (const [id, art] of Object.entries(artifacts)) {
    if (!art || typeof art !== "object") continue;
    checkEntry(id, art.file, art.integrity, art.isCritical === true);
    const deps = Array.isArray(art.deps) ? art.deps : [];
    for (const depKey of deps) {
      if (!Object.prototype.hasOwnProperty.call(artifacts, depKey)) {
        addBroken(id, depKey, "missing_key");
      }
    }
  }

  /* ---- unlisted_purl：与 SBOM 文件内 purl 全集对账 ---- */
  let sbomPurls = null;
  if (typeof manifest.sbomFile === "string") {
    try {
      const bom = JSON.parse(fs.readFileSync(path.join(distDir, manifest.sbomFile), "utf8"));
      sbomPurls = new Set();
      if (bom && Array.isArray(bom.components)) {
        for (const c of bom.components) {
          if (c && typeof c.purl === "string" && c.purl !== "") sbomPurls.add(c.purl);
        }
      }
    } catch {
      sbomPurls = null;
    }
  }
  if (sbomPurls) {
    for (const [id, art] of Object.entries(artifacts)) {
      if (art && typeof art.purl === "string" && art.purl !== "" && !sbomPurls.has(art.purl)) {
        addBroken(id, art.purl, "unlisted_purl");
      }
    }
  }

  brokenRefs.sort((a, b) =>
    (a.entry < b.entry) ? -1 : (a.entry > b.entry) ? 1
    : (a.ref < b.ref) ? -1 : (a.ref > b.ref) ? 1
    : (a.reason < b.reason) ? -1 : (a.reason > b.reason) ? 1 : 0);
  sriFailures.sort((a, b) =>
    (a.entry < b.entry) ? -1 : (a.entry > b.entry) ? 1
    : (a.reason < b.reason) ? -1 : (a.reason > b.reason) ? 1 : 0);

  /* ---- import_cycles：artifacts 依赖图 ---- */
  const adjacency = new Map();
  for (const id of Object.keys(artifacts)) adjacency.set(id, new Set());
  for (const [id, art] of Object.entries(artifacts)) {
    if (!art || !Array.isArray(art.deps)) continue;
    for (const depKey of art.deps) {
      if (adjacency.has(depKey)) adjacency.get(id).add(depKey);
    }
  }
  const importCycles = findSimpleCycles(adjacency, [...adjacency.keys()].sort());

  /* ---- secret_findings：SourceMap 凭据溯源 ---- */
  const findings = [];
  const findingKeys = new Set();
  for (const full of walkFiles(distDir)) {
    if (!SOURCE_SCAN_EXTS.has(path.extname(full))) continue;
    let text;
    try {
      text = fs.readFileSync(full, "utf8");
    } catch {
      continue;
    }
    SOURCEMAP_RE.lastIndex = 0;
    let mm;
    let lastRef = null;
    while ((mm = SOURCEMAP_RE.exec(text)) !== null) lastRef = mm[1];
    if (!lastRef) continue;

    const genFileRel = toPosixRelative(distDir, full);
    let mapText = null;
    let mapFilePath = full;

    if (lastRef.startsWith("data:")) {
      const comma = lastRef.indexOf(",");
      if (comma < 0) continue;
      const meta = lastRef.slice(5, comma);
      const payload = lastRef.slice(comma + 1);
      try {
        mapText = /;base64/i.test(meta)
          ? Buffer.from(payload, "base64").toString("utf8")
          : decodeURIComponent(payload);
      } catch {
        continue;
      }
      mapFilePath = full;
    } else {
      const cleanRef = lastRef.split(/[?#]/, 1)[0];
      mapFilePath = path.resolve(path.dirname(full), cleanRef);
      try {
        mapText = fs.readFileSync(mapFilePath, "utf8");
      } catch {
        continue;
      }
    }
    extractSecretsFromMap(mapText, mapFilePath, genFileRel, findings);
  }

  const secretFindings = [];
  for (const f of findings) {
    const key = `${f.gen_file}\u0000${f.gen_line}\u0000${f.gen_col}\u0000${f.kind}`;
    if (findingKeys.has(key)) continue;
    findingKeys.add(key);
    secretFindings.push(f);
  }
  secretFindings.sort((a, b) => {
    const keys = ["gen_file", "gen_line", "gen_col", "kind"];
    for (const k of keys) {
      const x = a[k];
      const y = b[k];
      if (x < y) return -1;
      if (x > y) return 1;
    }
    return 0;
  });

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: importCycles,
    secret_findings: secretFindings,
  };
}

/* ============================== bench ============================== */

function runBench() {
  const t0 = performance.now();
  const sha = "a".repeat(64);
  const components = [];
  const dependencies = [];
  for (let i = 0; i < 200; i++) {
    components.push({
      bomRef: `c${i}`,
      purl: i % 10 === 0 ? `pkg:npm/bad@latest` : `pkg:npm/lib${i}@1.0.${i}`,
      license: i % 12 === 0 ? "MIT OR AGPL-3.0" : "MIT",
      downloadUrl: i % 8 === 0 ? "http://169.254.169.254/a.tgz" : `https://registry.public.test/lib${i}.tgz`,
      hashes: [{ alg: "SHA-256", content: sha }],
      externalRefs: [{ type: "website", url: "https://docs.public.test" }],
    });
    dependencies.push({ ref: `c${i}`, dependsOn: i > 0 ? [`c${i - 1}`] : [] });
  }
  const sample = { bomVersion: 1, deniedLicenses: ["AGPL-3.0", "GPL-3.0-only"], components, dependencies };
  for (let r = 0; r < 10; r++) cleanSbom(sample);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "sbomguard-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const ep = Buffer.from("export const app=1;\n");
    fs.writeFileSync(path.join(assets, "app.js"), ep);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const artifacts = {};
    const bomComps = [];
    for (let i = 0; i < 40; i++) {
      const b = Buffer.from(`export const a${i}=${i};\n`);
      const rel = `assets/a${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      const purl = `pkg:npm/a${i}@1.0.0`;
      bomComps.push({ bomRef: `a${i}`, purl });
      artifacts[`a${i}`] = {
        file: rel,
        purl,
        isCritical: i % 2 === 0,
        deps: i > 0 ? [`a${i - 1}`] : [],
        integrity: sri(b),
      };
    }
    fs.writeFileSync(path.join(assets, "bom.cdx"), JSON.stringify({ components: bomComps }));
    fs.writeFileSync(
      path.join(tmp, "release-sbom-manifest.json"),
      JSON.stringify({
        entrypoint: { file: "assets/app.js", integrity: sri(ep) },
        sbomFile: "assets/bom.cdx",
        artifacts,
      }),
    );
    for (let k = 0; k < 5; k++) auditDist(tmp);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  const dt = (performance.now() - t0) / 1000;
  console.log(JSON.stringify({ ok: true, elapsed_sec: Number(dt.toFixed(4)) }));
}

/* ============================== CLI ============================== */

const [, , cmd, arg] = process.argv;
if (cmd === "clean") {
  console.log(JSON.stringify(cleanSbom(JSON.parse(fs.readFileSync(arg, "utf8")))));
} else if (cmd === "audit") {
  console.log(JSON.stringify(auditDist(arg)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node sbomguard.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
