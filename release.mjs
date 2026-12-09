import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { idPattern, object, record } from "./policy.mjs";

const RESERVED = new Set(["__proto__", "constructor", "prototype"]);
const STRONG_HASH = /^sha(?:384|512)-([A-Za-z0-9+/]+={0,2})$/;
const PATH_RE = /^publish\/(?!\/)(?:[A-Za-z0-9._-]+\/)*[A-Za-z0-9._-]+$/;
const REF_RE = /^(page|asset|layout):([A-Za-z][A-Za-z0-9_-]{0,63})$/;

const byKey = (a, b) => a.entry < b.entry ? -1 : a.entry > b.entry ? 1
  : ((a.ref ?? a.file ?? "") < (b.ref ?? b.file ?? "") ? -1
    : (a.ref ?? a.file ?? "") > (b.ref ?? b.file ?? "") ? 1
      : (a.reason < b.reason ? -1 : a.reason > b.reason ? 1 : 0));

function walkPublish(directory, rootPath) {
  const found = new Map();
  const visit = (dir) => {
    let items;
    try {
      items = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const item of items) {
      if (item.isSymbolicLink()) continue;
      const full = path.join(dir, item.name);
      if (item.isDirectory()) {
        visit(full);
      } else if (item.isFile()) {
        found.set(path.relative(rootPath, full).split(path.sep).join("/"), full);
      }
    }
  };
  visit(directory);
  return found;
}

const SECRET_PATTERNS = [
  ["aws_access_key", /\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA)[0-9A-Z]{16}\b/g],
  ["github_token", /\bgh[pousr]_[A-Za-z0-9]{20,255}\b/g],
  ["stripe_secret", /\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,}\b/g],
  ["private_key", /-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----/g],
  ["embedded_credential", /\b(?:[A-Za-z0-9_]*(?:api[_-]?key|access[_-]?token|secret[_-]?key|auth[_-]?token|client[_-]?secret|passwd|password)|apiKey|accessToken|clientSecret)\b\s*[:=]\s*["'][^"'\s]{6,}["']/gi],
];

function findSecrets(text) {
  const hits = [];
  for (const [kind, pattern] of SECRET_PATTERNS) {
    pattern.lastIndex = 0;
    let match;
    while ((match = pattern.exec(text))) {
      hits.push({ kind, start: match.index, text: match[0] });
    }
  }
  return hits;
}

/* ---------------- source map (ECMA-426 / source map v3) ---------------- */

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_MAP = new Map(B64.split("").map((char, index) => [char, index]));

function decodeVlq(segment, position) {
  let result = 0;
  let shift = 0;
  let continuation;
  do {
    if (position.at >= segment.length) return null;
    const digit = B64_MAP.get(segment[position.at++]);
    if (digit === undefined) return null;
    continuation = digit & 32;
    result += (digit & 31) << shift;
    shift += 5;
  } while (continuation);
  const negative = result & 1;
  result >>= 1;
  return negative ? -result : result;
}

// Decode mappings into per-line segments with cumulative coordinates.
function decodeMappings(mappings) {
  const lines = [];
  let genLine = 0;
  let genCol = 0;
  let source = 0;
  let origLine = 0;
  let origCol = 0;
  let name = 0;
  lines[0] = [];
  for (const line of mappings.split(";")) {
    genCol = 0;
    if (line.length) {
      for (const segment of line.split(",")) {
        if (!segment) continue;
        const pos = { at: 0 };
        const deltaCol = decodeVlq(segment, pos);
        if (deltaCol === null) break;
        genCol += deltaCol;
        const segmentRecord = { genLine, genCol };
        if (pos.at < segment.length) {
          const deltaSource = decodeVlq(segment, pos);
          const deltaOrigLine = decodeVlq(segment, pos);
          const deltaOrigCol = decodeVlq(segment, pos);
          if (deltaSource === null || deltaOrigLine === null || deltaOrigCol === null) break;
          source += deltaSource;
          origLine += deltaOrigLine;
          origCol += deltaOrigCol;
          segmentRecord.source = source;
          segmentRecord.origLine = origLine;
          segmentRecord.origCol = origCol;
          if (pos.at < segment.length) {
            const deltaName = decodeVlq(segment, pos);
            if (deltaName !== null) name += deltaName;
          }
        }
        lines[genLine].push(segmentRecord);
      }
    }
    genLine++;
    lines[genLine] = lines[genLine] || [];
  }
  return lines;
}

function resolveInside(root, candidate) {
  const target = path.normalize(path.join(root, candidate));
  const rootWithSep = root.endsWith(path.sep) ? root : root + path.sep;
  if (target !== root && !target.startsWith(rootWithSep)) return null;
  return target;
}

function parseSourceMap(raw) {
  let map;
  try {
    map = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!record(map) || map.version !== 3 || typeof map.mappings !== "string") return null;
  return map;
}

function mapIndex(map) {
  const sources = Array.isArray(map.sources) ? map.sources.map(String) : [];
  const sourceRoot = typeof map.sourceRoot === "string" ? map.sourceRoot : "";
  const contents = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
  const index = [];
  const push = (decoded, offsetLine, offsetCol) => {
    decoded.forEach((segments, line) => {
      for (const segment of segments) {
        if (segment.source === undefined) continue;
        index.push({
          genLine: line + offsetLine,
          genCol: segment.genCol + (line === 0 ? offsetCol : 0),
          source: segment.source,
          origLine: segment.origLine,
        });
      }
    });
  };
  if (Array.isArray(map.sections) && map.sections.length) {
    for (const section of map.sections) {
      if (!record(section) || !record(section.offset) ||
          typeof section.offset.line !== "number" || typeof section.offset.column !== "number") continue;
      const nested = record(section.map) ? section.map : null;
      if (!nested || typeof nested.mappings !== "string") continue;
      push(decodeMappings(nested.mappings), section.offset.line, section.offset.column);
    }
  } else {
    push(decodeMappings(map.mappings), 0, 0);
  }
  return { sources, sourceRoot, contents, index };
}

function sourceName(sourceRoot, source) {
  if (sourceRoot) {
    const joined = sourceRoot.endsWith("/") ? sourceRoot + source : sourceRoot + "/" + source;
    try {
      return new URL(joined, "http://map.invalid/").pathname.replace(/^\/+/, "");
    } catch {
      return source;
    }
  }
  return source;
}

function collectMapSecrets(root, jsFile, relPath, findings) {
  let text;
  try {
    text = fs.readFileSync(jsFile, "utf8");
  } catch {
    return;
  }
  const annotations = [...text.matchAll(/\/\/[#@]\s*sourceMappingURL=(\S+)\s*$/gm)];
  if (!annotations.length) return;
  const url = annotations[annotations.length - 1][1].trim();
  let raw;
  if (url.startsWith("data:")) {
    const comma = url.indexOf(",");
    if (comma === -1) return;
    const meta = url.slice(5, comma);
    const payload = url.slice(comma + 1);
    try {
      raw = meta.includes("base64")
        ? Buffer.from(payload, "base64").toString("utf8")
        : decodeURIComponent(payload);
    } catch {
      return;
    }
  } else {
    if (/^[a-z][a-z0-9+.-]*:/i.test(url) || url.startsWith("//")) return;
    const mapPath = resolveInside(root, path.join(path.dirname(relPath), url));
    if (!mapPath) return;
    try {
      raw = fs.readFileSync(mapPath, "utf8");
    } catch {
      return;
    }
  }
  const map = parseSourceMap(raw);
  if (!map) return;
  const parsed = mapIndex(map);
  if (!parsed.index.length) return;

  const genLines = text.split("\n");
  const sourceSecrets = new Map(); // source -> line -> kinds
  parsed.sources.forEach((source, sourceIndex) => {
    const content = parsed.contents[sourceIndex];
    if (typeof content !== "string") return;
    const byLine = new Map();
    for (const hit of findSecrets(content)) {
      const line = content.slice(0, hit.start).split("\n").length - 1;
      if (!byLine.has(line)) byLine.set(line, new Set());
      byLine.get(line).add(hit.kind);
    }
    sourceSecrets.set(sourceIndex, byLine);
  });

  const chosen = new Map();
  for (const segment of parsed.index) {
    const byLine = sourceSecrets.get(segment.source);
    if (!byLine || !byLine.has(segment.origLine)) continue;
    for (const kind of byLine.get(segment.origLine)) {
      const key = segment.source + "\u0000" + segment.origLine + "\u0000" + kind;
      const current = chosen.get(key);
      if (!current || segment.genLine < current.genLine ||
          (segment.genLine === current.genLine && segment.genCol < current.genCol)) {
        chosen.set(key, { genLine: segment.genLine, genCol: segment.genCol });
      }
    }
  }
  for (const [key, coordinate] of chosen) {
    const [sourceIndexText, origLineText, kind] = key.split("\u0000");
    const sourceIndex = Number(sourceIndexText);
    const genText = genLines[coordinate.genLine] || "";
    findings.push({
      gen_file: relPath,
      gen_line: coordinate.genLine + 1,
      gen_col: genText.slice(0, coordinate.genCol).length + 1,
      orig_source: sourceName(parsed.sourceRoot, parsed.sources[sourceIndex]),
      orig_line: Number(origLineText) + 1,
      kind,
    });
  }
}

/* ---------------- release manifest audit ---------------- */

export function releaseReport(root, manifestName, groups) {
  const manifestPath = path.join(root, manifestName);
  let manifest = {};
  const manifestStat = fs.lstatSync(manifestPath, { throwIfNoEntry: false });
  if (manifestStat?.isFile()) {
    try {
      manifest = object(JSON.parse(fs.readFileSync(manifestPath, "utf8")));
    } catch {
      manifest = {};
    }
  }
  const files = walkPublish(path.join(root, "publish"), root);

  const entries = new Map();
  const invalidNames = [];
  for (const [group, prefix, required] of groups) {
    const bucket = object(manifest[group]);
    for (const [name, item] of Object.entries(bucket)) {
      const ref = prefix + ":" + name;
      if (!idPattern.test(name) || RESERVED.has(name)) {
        invalidNames.push({ entry: ref, ref, reason: "invalid_key" });
        continue;
      }
      entries.set(ref, { item: record(item) ? item : null, required: required === true });
    }
  }

  const broken_refs = [...invalidNames];
  const sri_failures = [];
  const registered = new Set();
  const adjacency = new Map();

  for (const [entry, descriptor] of entries) {
    adjacency.set(entry, []);
    const item = descriptor.item;
    if (record(item) && typeof item.path === "string") {
      const asset = item.path;
      if (!PATH_RE.test(asset) || asset.includes("\\") ||
          asset.split("/").includes("..")) {
        broken_refs.push({ entry, ref: asset, reason: "invalid_path" });
      } else if (!files.has(asset)) {
        broken_refs.push({ entry, ref: asset, reason: "missing_file" });
      } else {
        registered.add(asset);
        const integrity = typeof item.integrity === "string"
          ? STRONG_HASH.exec(item.integrity) : null;
        if (integrity) {
          const algorithm = item.integrity.startsWith("sha384-") ? "sha384" : "sha512";
          const actual = createHash(algorithm).update(fs.readFileSync(files.get(asset))).digest("base64");
          if (actual !== integrity[1]) {
            sri_failures.push({ entry, file: asset, reason: "mismatch" });
          }
        } else if (descriptor.required || item.critical === true) {
          sri_failures.push({ entry, file: asset, reason: "weak_or_missing_sri" });
        }
      }
    }
    if (record(item) && Array.isArray(item.requires)) {
      for (const reference of item.requires) {
        if (typeof reference !== "string" || !REF_RE.test(reference)) {
          broken_refs.push({ entry, ref: String(reference), reason: "invalid_key" });
          continue;
        }
        if (!entries.has(reference)) {
          broken_refs.push({ entry, ref: reference, reason: "missing_key" });
          continue;
        }
        adjacency.get(entry).push(reference);
      }
    }
  }

  // Enumerate every simple directed cycle, reported from its smallest node.
  const nodes = new Set(adjacency.keys());
  const ordered = [...nodes].sort();
  const cycles = [];
  const seenCycles = new Set();
  for (const start of ordered) {
    const pathStack = [];
    const onPath = new Set();
    const visit = (node) => {
      pathStack.push(node);
      onPath.add(node);
      for (const next of adjacency.get(node) || []) {
        if (next < start || !nodes.has(next)) continue;
        if (next === start) {
          const cycle = [...pathStack, start];
          const key = cycle.join("|");
          if (!seenCycles.has(key)) {
            seenCycles.add(key);
            cycles.push(cycle);
          }
        } else if (!onPath.has(next)) {
          visit(next);
        }
      }
      onPath.delete(node);
      pathStack.pop();
    };
    visit(start);
  }
  cycles.sort((one, two) => {
    const length = Math.min(one.length, two.length);
    for (let i = 0; i < length; i++) {
      if (one[i] !== two[i]) return one[i] < two[i] ? -1 : 1;
    }
    return one.length - two.length;
  });

  const orphan_assets = [...files.keys()]
    .filter((name) => !registered.has(name) && !name.endsWith(".map"))
    .sort();

  const secret_findings = [];
  for (const [relPath, fullPath] of files) {
    if (relPath.endsWith(".js") || relPath.endsWith(".mjs") || relPath.endsWith(".cjs")) {
      collectMapSecrets(root, fullPath, relPath, secret_findings);
    }
  }
  secret_findings.sort((a, b) =>
    a.gen_file < b.gen_file ? -1 : a.gen_file > b.gen_file ? 1
      : a.gen_line - b.gen_line || a.gen_col - b.gen_col
      || (a.kind < b.kind ? -1 : a.kind > b.kind ? 1
        : (a.orig_source < b.orig_source ? -1 : a.orig_source > b.orig_source ? 1
          : a.orig_line - b.orig_line)));

  return {
    ok: true,
    orphan_assets,
    broken_refs: dedupe(broken_refs).sort(byKey),
    sri_failures: dedupe(sri_failures).sort(byKey),
    import_cycles: cycles,
    secret_findings,
  };
}

function dedupe(items) {
  const seen = new Set();
  const out = [];
  for (const item of items) {
    const key = JSON.stringify(item);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(item);
  }
  return out;
}
