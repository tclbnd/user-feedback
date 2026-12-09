import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { object, list, idPattern, isReservedKey } from "./policy.mjs";

const STRONG_ALGORITHMS = new Set(["sha384", "sha512"]);
const JS_SUFFIXES = new Set([".js", ".mjs", ".cjs"]);

function readManifest(root, manifestName) {
  const file = path.join(root, manifestName);
  const stat = fs.lstatSync(file, { throwIfNoEntry: false });
  if (!stat?.isFile()) return {};
  return object(JSON.parse(fs.readFileSync(file, "utf8")));
}

function scanPublish(root) {
  const files = new Map();
  const directory = path.join(root, "publish");
  const stat = fs.lstatSync(directory, { throwIfNoEntry: false });
  if (!stat?.isDirectory()) return files;
  const walk = (dir, prefix) => {
    for (const item of fs.readdirSync(dir, { withFileTypes: true })) {
      if (item.isSymbolicLink()) continue;
      const rel = prefix ? prefix + "/" + item.name : item.name;
      const abs = path.join(dir, item.name);
      if (item.isDirectory()) walk(abs, rel);
      else if (item.isFile()) files.set("publish/" + rel, abs);
    }
  };
  walk(directory, "");
  return files;
}

function validPublishPath(p) {
  if (typeof p !== "string" || !p.startsWith("publish/")) return false;
  const rel = p.slice("publish/".length);
  if (!rel || rel.includes("\\") || rel.startsWith("/")) return false;
  for (const segment of rel.split("/")) {
    if (!segment || segment === "." || segment === "..") return false;
  }
  return true;
}

function validEntryName(name) {
  return typeof name === "string" && idPattern.test(name) && !isReservedKey(name);
}

function digestOf(absolute, algorithm) {
  return createHash(algorithm).update(fs.readFileSync(absolute)).digest("base64");
}

// 收集环：每条简单有向环从字典序最小的节点出发并在末尾重复一次。
function collectCycles(graph) {
  const nodes = [...graph.keys()].sort();
  const cycles = [];
  const dfs = (start, current, trail, onTrail) => {
    for (const neighbor of graph.get(current)) {
      if (neighbor < start) continue;              // 保证 start 是环上最小节点
      if (neighbor === start) {
        cycles.push([...trail, start]);
      } else if (!onTrail.has(neighbor)) {
        onTrail.add(neighbor);
        trail.push(neighbor);
        dfs(start, neighbor, trail, onTrail);
        trail.pop();
        onTrail.delete(neighbor);
      }
    }
  };
  for (const start of nodes) {
    dfs(start, start, [start], new Set([start]));
  }
  cycles.sort((a, b) => {
    for (let i = 0; i < Math.max(a.length, b.length); i++) {
      if (i >= a.length) return -1;
      if (i >= b.length) return 1;
      if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
    }
    return 0;
  });
  return cycles;
}

const B64_CHARS = new Map("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/".split("").map((c, i) => [c, i]));

function decodeVLQ(text) {
  const values = [];
  let value = 0;
  let shift = 0;
  for (const ch of text) {
    const digit = B64_CHARS.get(ch);
    if (digit === undefined) throw new Error("bad vlq");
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
  if (shift !== 0) throw new Error("bad vlq");
  return values;
}

// 解析 v3 映射（含分段），生成 源->原始行->最早生成坐标 的索引。
function buildMappingIndex(sourceMap) {
  if (!sourceMap || sourceMap.version !== 3 || typeof sourceMap.mappings !== "string") return new Map();
  const sections = Array.isArray(sourceMap.sections)
    ? sourceMap.sections
    : [{ offset: { line: 0, column: 0 }, map: sourceMap }];
  const index = new Map();
  for (const section of sections) {
    const map = section?.map;
    if (!map || typeof map.mappings !== "string") continue;
    const lineOffset = section.offset?.line ?? 0;
    const columnOffset = section.offset?.column ?? 0;
    // 每个分段的 VLQ 累积状态独立归零
    let srcFile = 0;
    let srcLine = 0;
    let srcColumn = 0;
    let genColumn = 0;
    const lines = map.mappings.split(";");
    for (let line = 0; line < lines.length; line++) {
      genColumn = 0;
      const fields = lines[line] ? lines[line].split(",") : [];
      for (const field of fields) {
        if (!field) continue;
        let values;
        try { values = decodeVLQ(field); } catch { continue; }
        if (values.length < 4) continue;
        genColumn += values[0];
        srcFile += values[1];
        srcLine += values[2];
        srcColumn += values[3];
        const key = srcFile + ":" + srcLine;
        const genLine = lineOffset + line;
        const genCol = (line === 0 ? columnOffset : 0) + genColumn;
        const previous = index.get(key);
        if (!previous || genLine < previous.genLine ||
          (genLine === previous.genLine && genCol < previous.genCol)) {
          index.set(key, { genLine, genCol });
        }
      }
    }
  }
  return index;
}

const SECRET_PATTERNS = [
  ["private_key", /-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----/],
  ["aws_access_key", /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/],
  ["github_token", /\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,255}\b/],
  ["stripe_secret", /\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,99}\b/],
  ["embedded_credential", /(?:^|[[\s,;{(])(?:"|')?[A-Za-z0-9_.-]*(?:api[_-]?key|access[_-]?key|secret[_-]?key|client[_-]?secret|auth[_-]?token|access[_-]?token|secret|token|password|passwd|credential)[A-Za-z0-9_.-]*(?:"|')?\s*[:=]\s*(?:"|')([^"'\s,;}]{6,})(?:"|')/i],
];

function detectKinds(line) {
  const kinds = [];
  for (const [kind, pattern] of SECRET_PATTERNS) {
    if (pattern.test(line)) kinds.push(kind);
  }
  return kinds;
}

function decodeDataUrl(annotation) {
  const dataAt = annotation.indexOf(",");
  const meta = annotation.slice(0, dataAt);
  const payload = annotation.slice(dataAt + 1);
  if (/base64/i.test(meta)) {
    try { return JSON.parse(Buffer.from(payload, "base64").toString("utf8")); } catch { return null; }
  }
  try { return JSON.parse(decodeURIComponent(payload)); } catch { return null; }
}

function loadSourceMap(root, absolute, jsBody) {
  const matches = [...jsBody.matchAll(/\/\/[#@]\s*sourceMappingURL=(.*?)\s*$/gm)];
  if (!matches.length) return null;
  const annotation = matches[matches.length - 1][1].trim();
  if (annotation.startsWith("data:")) return decodeDataUrl(annotation.slice("data:".length));
  if (/^[a-z]+:/i.test(annotation)) return null; // 离线不解析外部协议地址
  const directory = path.dirname(absolute);
  const target = path.resolve(directory, annotation.split(/[?#]/, 1)[0]);
  const rootPrefix = path.resolve(root) + path.sep;
  if (!target.startsWith(rootPrefix)) return null;
  const stat = fs.lstatSync(target, { throwIfNoEntry: false });
  if (!stat?.isFile()) return null;
  try { return JSON.parse(fs.readFileSync(target, "utf8")); } catch { return null; }
}

function scanSecrets(root, files) {
  const findings = [];
  for (const [rel, absolute] of files) {
    if (!JS_SUFFIXES.has(path.extname(rel))) continue;
    const body = fs.readFileSync(absolute, "utf8");
    const sourceMap = loadSourceMap(root, absolute, body);
    if (!sourceMap) continue;
    const sources = list(sourceMap.sources).map(String);
    const contents = list(sourceMap.sourcesContent);
    const index = buildMappingIndex(sourceMap);
    const sourceRoot = typeof sourceMap.sourceRoot === "string"
      ? sourceMap.sourceRoot.replace(/\/+$/, "") : "";
    for (let srcIndex = 0; srcIndex < sources.length; srcIndex++) {
      const content = contents[srcIndex];
      if (typeof content !== "string") continue;
      const seen = new Set();
      const lines = content.split("\n");
      for (let lineNo = 0; lineNo < lines.length; lineNo++) {
        const kinds = detectKinds(lines[lineNo]);
        if (!kinds.length) continue;
        const mapped = index.get(srcIndex + ":" + lineNo);
        if (!mapped) continue; // 缺少对应映射点时没有发现项
        const origSource = sourceRoot ? sourceRoot + "/" + sources[srcIndex] : sources[srcIndex];
        for (const kind of kinds) {
          if (seen.has(kind)) continue;
          seen.add(kind);
          findings.push({
            gen_file: rel,
            gen_line: mapped.genLine + 1,
            gen_col: mapped.genCol + 1,
            orig_source: origSource,
            orig_line: lineNo + 1,
            kind,
          });
        }
      }
    }
  }
  findings.sort((a, b) =>
    (a.gen_file < b.gen_file ? -1 : a.gen_file > b.gen_file ? 1 : 0) ||
    a.gen_line - b.gen_line ||
    a.gen_col - b.gen_col ||
    (a.kind < b.kind ? -1 : a.kind > b.kind ? 1 : 0) ||
    (a.orig_source < b.orig_source ? -1 : a.orig_source > b.orig_source ? 1 : 0) ||
    a.orig_line - b.orig_line);
  return findings;
}

export function releaseReport(root, manifestName, groups) {
  const manifest = readManifest(root, manifestName);
  const files = scanPublish(root);
  const entries = new Map();
  for (const [group, prefix] of groups) {
    const bucket = object(manifest[group]);
    for (const [name, item] of Object.entries(bucket)) {
      entries.set(prefix + ":" + name, { item, name, group, prefix });
    }
  }

  const brokenRefs = [];
  const sriFailures = [];
  const registered = new Set();
  const graph = new Map();

  for (const [entry, descriptor] of entries) {
    const { item, name } = descriptor;
    if (!validEntryName(name)) {
      brokenRefs.push({ entry, ref: name, reason: "invalid_key" });
      continue;
    }
    const edges = new Set();
    graph.set(entry, edges); // 名字合法的条目都进入依赖图，即便文件缺失
    if (typeof item?.path !== "string" || !validPublishPath(item.path)) {
      brokenRefs.push({ entry, ref: typeof item?.path === "string" ? item.path : "", reason: "invalid_path" });
      continue;
    }
    const asset = item.path;
    const absolute = files.get(asset);
    if (!absolute) {
      brokenRefs.push({ entry, ref: asset, reason: "missing_file" });
      continue;
    }
    const stat = fs.lstatSync(absolute, { throwIfNoEntry: false });
    if (!stat?.isFile()) {
      brokenRefs.push({ entry, ref: asset, reason: "invalid_path" });
      continue;
    }
    registered.add(asset);
    for (const reference of list(item.requires)) {
      if (typeof reference !== "string") continue;
      const splitAt = reference.indexOf(":");
      const prefix = splitAt === -1 ? "" : reference.slice(0, splitAt);
      const refName = splitAt === -1 ? reference : reference.slice(splitAt + 1);
      const knownPrefix = groups.some((group) => group[1] === prefix);
      if (!knownPrefix || !validEntryName(refName)) {
        brokenRefs.push({ entry, ref: reference, reason: "invalid_key" });
        continue;
      }
      if (!entries.has(reference)) {
        brokenRefs.push({ entry, ref: reference, reason: "missing_key" });
        continue;
      }
      edges.add(reference); // 重复边只记录一次
    }
    const match = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/.exec(item.integrity || "");
    const required = descriptor.group === "pages" || item.critical === true;
    if (match && digestOf(absolute, match[1]) !== match[2]) {
      sriFailures.push({ entry, file: asset, reason: "mismatch" }); // 对比失败优先记 mismatch
    } else if (required && (!match || !STRONG_ALGORITHMS.has(match[1]))) {
      sriFailures.push({ entry, file: asset, reason: "weak_or_missing_sri" });
    }
  }

  const dedupeRefs = new Map();
  for (const ref of brokenRefs) {
    const key = ref.entry + "|" + ref.ref + "|" + ref.reason;
    if (!dedupeRefs.has(key)) dedupeRefs.set(key, ref);
  }
  const sortedRefs = [...dedupeRefs.values()].sort((a, b) =>
    (a.entry < b.entry ? -1 : a.entry > b.entry ? 1 : 0) ||
    (a.ref < b.ref ? -1 : a.ref > b.ref ? 1 : 0) ||
    (a.reason < b.reason ? -1 : a.reason > b.reason ? 1 : 0));

  const dedupeSri = new Map();
  for (const failure of sriFailures) {
    const key = failure.entry + "|" + failure.file + "|" + failure.reason;
    if (!dedupeSri.has(key)) dedupeSri.set(key, failure);
  }
  const sortedSri = [...dedupeSri.values()].sort((a, b) =>
    (a.entry < b.entry ? -1 : a.entry > b.entry ? 1 : 0) ||
    (a.file < b.file ? -1 : a.file > b.file ? 1 : 0) ||
    (a.reason < b.reason ? -1 : a.reason > b.reason ? 1 : 0));

  const importCycles = collectCycles(graph);
  const orphanAssets = [...files.keys()]
    .filter((name) => !registered.has(name) && !name.endsWith(".map"))
    .sort();
  const secretFindings = scanSecrets(root, files);

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: sortedRefs,
    sri_failures: sortedSri,
    import_cycles: importCycles,
    secret_findings: secretFindings,
  };
}
