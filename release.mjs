import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { object, list, record, RESERVED } from "./policy.mjs";

const KEY_PATTERN = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;
const JS_EXTENSIONS = new Set([".js", ".mjs", ".cjs"]);

const compareArrays = (a, b) => {
  const length = Math.min(a.length, b.length);
  for (let i = 0; i < length; i++) {
    if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
  }
  return a.length - b.length;
};
const compareObjects = (keys) => (a, b) => {
  for (const key of keys) {
    if (a[key] !== b[key]) return a[key] < b[key] ? -1 : 1;
  }
  return 0;
};

function validAssetPath(value) {
  if (typeof value !== "string" || value.length === 0) return false;
  if (path.isAbsolute(value) || value.includes("\\")) return false;
  const normalized = value.split("/");
  if (normalized[0] !== "publish") return false;
  if (normalized.length < 2) return false;
  return normalized.slice(1).every((segment) =>
    segment !== "" && segment !== "." && segment !== "..");
}

function validEntryKey(kind, name) {
  if (kind === "renderer") return name === "renderer";
  return KEY_PATTERN.test(name) && !RESERVED.includes(name);
}

function walkPublish(directory) {
  const files = new Map();
  const visit = (current, relative) => {
    let entries;
    try {
      entries = fs.readdirSync(current, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const rel = relative === "" ? entry.name : relative + "/" + entry.name;
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) {
        visit(full, rel);
      } else if (entry.isFile()) {
        files.set("publish/" + rel, full);
      }
    }
  };
  if (fs.lstatSync(directory, { throwIfNoEntry: false })?.isDirectory()) {
    visit(directory, "");
  }
  return files;
}

// --- Source map support (ECMA-426 style v3 maps, including index maps) -----

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_VALUES = new Map([...B64].map((char, index) => [char, index]));

function decodeVlqSegment(segment) {
  const values = [];
  let value = 0;
  let shift = 0;
  for (const char of segment) {
    const digit = B64_VALUES.get(char);
    if (digit === undefined) return null;
    const continuation = digit & 32;
    value += (digit & 31) << shift;
    if (continuation) {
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

// Returns, per generated line, a list of [generatedColumn, sourceIndex,
// originalLine, originalColumn] mapping entries.
function parseMappings(mappings) {
  const lines = [];
  const genLines = mappings.split(";");
  let sourceCursor = 0;
  let originalLineCursor = 0;
  let originalColumnCursor = 0;
  for (const line of genLines) {
    const entries = [];
    if (line !== "") {
      let generatedColumn = 0;
      for (const segment of line.split(",")) {
        const values = decodeVlqSegment(segment);
        if (values === null || values.length === 0) continue;
        generatedColumn += values[0];
        if (values.length >= 4) {
          sourceCursor += values[1];
          originalLineCursor += values[2];
          originalColumnCursor += values[3];
          entries.push([generatedColumn, sourceCursor, originalLineCursor, originalColumnCursor]);
        }
      }
    }
    lines.push(entries);
  }
  return lines;
}

function flattenSections(map) {
  // An index map carries "sections"; flatten into a plain v3 map by applying
  // each section's generated offset.
  const sections = list(map.sections);
  if (sections.length === 0) return null;
  let sources = [];
  let sourcesContent = [];
  const perLine = [];
  for (const section of sections) {
    if (!record(section) || !record(section.offset) || !record(section.map)) continue;
    const offsetLine = Number(section.offset.line) || 0;
    const offsetColumn = Number(section.offset.column) || 0;
    const innerRaw = section.map;
    const inner = flattenSections(innerRaw) ?? innerRaw;
    const innerRoot = typeof inner.sourceRoot === "string" ? inner.sourceRoot : "";
    const baseSources = sources.length;
    sources = sources.concat(list(inner.sources).map((name) =>
      joinSource(innerRoot, String(name))));
    sourcesContent = sourcesContent.concat(list(inner.sourcesContent));
    const lines = parseMappings(typeof inner.mappings === "string" ? inner.mappings : "");
    lines.forEach((entries, lineIndex) => {
      const target = offsetLine + lineIndex;
      while (perLine.length <= target) perLine.push([]);
      for (const [column, sourceIndex, origLine, origColumn] of entries) {
        perLine[target].push([
          lineIndex === 0 ? column + offsetColumn : column,
          baseSources + sourceIndex, origLine, origColumn,
        ]);
      }
    });
  }
  return { sources, sourcesContent, perLine, sourceRoot: map.sourceRoot ?? "" };
}

function loadMap(mapReference, generatedFile) {
  let text;
  if (mapReference.startsWith("data:")) {
    const comma = mapReference.indexOf(",");
    if (comma === -1) return null;
    const meta = mapReference.slice(0, comma);
    const payload = mapReference.slice(comma + 1);
    try {
      text = meta.includes(";base64")
        ? Buffer.from(payload, "base64").toString("utf8")
        : decodeURIComponent(payload);
    } catch {
      return null;
    }
  } else {
    const baseDir = path.resolve(path.dirname(generatedFile));
    const target = path.resolve(baseDir, mapReference);
    if (target !== baseDir && !target.startsWith(baseDir + path.sep)) {
      return null;
    }
    try {
      text = fs.readFileSync(target, "utf8");
    } catch {
      return null;
    }
  }
  let map;
  try {
    map = JSON.parse(text);
  } catch {
    return null;
  }
  if (!record(map)) return null;
  if (list(map.sections).length > 0) return flattenSections(map);
  return {
    sources: list(map.sources).map(String),
    sourcesContent: list(map.sourcesContent),
    perLine: parseMappings(typeof map.mappings === "string" ? map.mappings : ""),
    sourceRoot: typeof map.sourceRoot === "string" ? map.sourceRoot : "",
  };
}

const SECRET_PATTERNS = [
  ["aws_access_key", /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/g],
  ["github_token", /\bgh[pousr]_[A-Za-z0-9]{36,255}\b/g],
  ["stripe_secret", /\bsk_live_[A-Za-z0-9]{24,99}\b/g],
  ["private_key", /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/g],
  ["embedded_credential",
    new RegExp("\\b[A-Za-z0-9_]*(?:key|token|secret|password|passwd|credential)\\s*[:=]\\s*(\"[^\"]{3,}\"|'[^']{3,}')", "gi")],
];

function findSecrets(text) {
  const hits = [];
  for (const [kind, pattern] of SECRET_PATTERNS) {
    pattern.lastIndex = 0;
    let match;
    while ((match = pattern.exec(text)) !== null) {
      hits.push({ kind, column: match.index, literal: match[0] });
      if (match.index === pattern.lastIndex) pattern.lastIndex++;
    }
  }
  return hits;
}

function joinSource(sourceRoot, source) {
  const root = typeof sourceRoot === "string" ? sourceRoot.replace(/\/+$/, "") : "";
  if (root === "" || /^[a-z]+:\/\//i.test(source) || source.startsWith("/")) return source;
  return root + "/" + source;
}

function scanSecrets(files) {
  const findings = [];
  const seen = new Set();
  for (const [rel, full] of files) {
    if (!JS_EXTENSIONS.has(path.extname(rel))) continue;
    let text;
    try {
      text = fs.readFileSync(full, "utf8");
    } catch {
      continue;
    }
    const lines = text.split(/\r\n|\n|\r/);
    // The mapping annotation is the last directive; tolerate trailing blank
    // lines produced by a final newline.
    let annotation = null;
    for (let index = lines.length - 1; index >= 0; index--) {
      const match = lines[index].match(/\/\/[#@]\s*sourceMappingURL=(\S+)\s*$/);
      if (match) {
        annotation = match;
        break;
      }
      if (lines[index].trim() !== "") break;
    }
    if (!annotation) continue;
    const map = loadMap(annotation[1].trim(), full);
    if (!map) continue;
    for (let lineIndex = 0; lineIndex < lines.length; lineIndex++) {
      const line = lines[lineIndex];
      for (const hit of findSecrets(line)) {
        const mappingsForLine = map.perLine[lineIndex];
        if (!mappingsForLine || mappingsForLine.length === 0) continue;
        let chosen = null;
        for (const entry of mappingsForLine) {
          if (entry[0] <= hit.column) chosen = entry;
          else break;
        }
        if (chosen === null) continue;
        const [, sourceIndex, origLineRaw] = chosen;
        const sourceName = map.sources[sourceIndex];
        if (sourceName === undefined) continue;
        const origLine = origLineRaw + 1;
        const sourceContent = map.sourcesContent[sourceIndex];
        if (typeof sourceContent === "string") {
          const sourceLines = sourceContent.split(/\r\n|\n|\r/);
          const target = sourceLines[origLineRaw];
          if (typeof target !== "string" || !target.includes(hit.literal)) continue;
        }
        const dedupe = joinSource(map.sourceRoot, sourceName) + "\u0000" +
          origLine + "\u0000" + hit.kind;
        if (seen.has(dedupe)) continue;
        seen.add(dedupe);
        findings.push({
          gen_file: rel,
          gen_line: lineIndex + 1,
          gen_col: hit.column + 1,
          orig_source: joinSource(map.sourceRoot, sourceName),
          orig_line: origLine,
          kind: hit.kind,
        });
      }
    }
  }
  findings.sort(compareObjects(
    ["gen_file", "gen_line", "gen_col", "kind", "orig_source", "orig_line"]));
  return findings;
}

// --- Import cycle enumeration ----------------------------------------------

function findCycles(graph) {
  const nodes = [...graph.keys()].sort();
  const cycles = [];
  const seen = new Set();

  function dfs(start, current, path, onPath) {
    for (const next of [...(graph.get(current) ?? [])].sort()) {
      if (next === start) {
        const cycle = path.concat(start);
        const key = cycle.join("\u0000");
        if (!seen.has(key)) {
          seen.add(key);
          cycles.push(cycle);
        }
      } else if (!onPath.has(next) && next > start) {
        onPath.add(next);
        path.push(next);
        dfs(start, next, path, onPath);
        path.pop();
        onPath.delete(next);
      }
    }
  }

  for (const start of nodes) {
    const onPath = new Set([start]);
    dfs(start, start, [start], onPath);
  }
  cycles.sort(compareArrays);
  return cycles;
}

export function releaseReport(root, manifestName, groups, standalone) {
  const file = path.join(root, manifestName);
  const manifest = fs.lstatSync(file, { throwIfNoEntry: false })?.isFile()
    ? object(JSON.parse(fs.readFileSync(file, "utf8"))) : {};
  const files = walkPublish(path.join(root, "publish"));

  const entries = new Map();
  if (standalone && Object.hasOwn(manifest, standalone[0])) {
    entries.set(standalone[1], manifest[standalone[0]]);
  }
  for (const [group, prefix] of groups) {
    for (const [name, item] of Object.entries(object(manifest[group]))) {
      entries.set(prefix + ":" + name, item);
    }
  }

  const registered = new Set();
  const brokenRefs = [];
  const sriFailures = [];
  const brokenRefKeys = new Set();
  const sriKeys = new Set();
  const graph = new Map();
  const addBroken = (entry, ref, reason) => {
    const key = entry + "\u0000" + ref + "\u0000" + reason;
    if (!brokenRefKeys.has(key)) {
      brokenRefKeys.add(key);
      brokenRefs.push({ entry, ref, reason });
    }
  };
  const addSri = (entry, fileRef, reason) => {
    const key = entry + "\u0000" + fileRef + "\u0000" + reason;
    if (!sriKeys.has(key)) {
      sriKeys.add(key);
      sriFailures.push({ entry, file: fileRef, reason });
    }
  };

  for (const [entryKey, item] of entries) {
    graph.set(entryKey, new Set());
    if (!record(item)) continue;

    // Dependency edges and reference validation are independent of whether
    // the entry's own asset exists on disk.
    for (const ref of list(item.requires)) {
      if (typeof ref !== "string" || ref.length === 0) {
        addBroken(entryKey, typeof ref === "string" ? ref : "", "invalid_key");
        continue;
      }
      const splitAt = ref.indexOf(":");
      const kind = splitAt === -1 ? "" : ref.slice(0, splitAt);
      const name = splitAt === -1 ? ref : ref.slice(splitAt + 1);
      const knownKind = kind === standalone[1] || groups.some(([, prefix]) => prefix === kind);
      if (!knownKind || !validEntryKey(kind, name)) {
        addBroken(entryKey, ref, "invalid_key");
        continue;
      }
      if (!entries.has(ref)) {
        addBroken(entryKey, ref, "missing_key");
        continue;
      }
      graph.get(entryKey).add(ref);
    }

    if (typeof item.path !== "string") continue;
    const asset = item.path;
    if (!validAssetPath(asset)) {
      addBroken(entryKey, asset, "invalid_path");
      continue;
    }
    if (!files.has(asset)) {
      addBroken(entryKey, asset, "missing_file");
      continue;
    }
    registered.add(asset);

    // Integrity: mismatches take priority over weak/missing digests.
    const integrity = typeof item.integrity === "string"
      ? /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/.exec(item.integrity)
      : null;
    if (integrity) {
      const actual = createHash(integrity[1])
        .update(fs.readFileSync(files.get(asset))).digest("base64");
      if (actual !== integrity[2]) {
        addSri(entryKey, asset, "mismatch");
      }
    } else if (standalone.includes(entryKey) || item.critical === true) {
      addSri(entryKey, asset, "weak_or_missing_sri");
    }
  }

  const importCycles = findCycles(graph);
  const orphanAssets = [...files.keys()]
    .filter((name) => !registered.has(name) && !name.endsWith(".map"))
    .sort();
  brokenRefs.sort(compareObjects(["entry", "ref", "reason"]));
  sriFailures.sort(compareObjects(["entry", "file", "reason"]));

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: importCycles,
    secret_findings: scanSecrets(files),
  };
}
