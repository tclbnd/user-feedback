import { createHash } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

export const digest = (bytes) => "sha384-" + createHash("sha384").update(toBuffer(bytes)).digest("base64");

function toBuffer(value) {
  if (Buffer.isBuffer(value)) return value;
  if (value instanceof Uint8Array) return Buffer.from(value);
  return Buffer.from(value ?? "");
}

const hashCache = new WeakMap();
function cachedBase64Digest(bytes, algorithm) {
  const buffer = toBuffer(bytes);
  let byAlgorithm = hashCache.get(buffer);
  if (!byAlgorithm) {
    byAlgorithm = new Map();
    hashCache.set(buffer, byAlgorithm);
  }
  let encoded = byAlgorithm.get(algorithm);
  if (encoded === undefined) {
    encoded = createHash(algorithm).update(buffer).digest("base64");
    byAlgorithm.set(algorithm, encoded);
  }
  return encoded;
}

// Recursively catalogs the ordinary files inside <root>/<folder>. Symlinks are
// recorded separately and never followed.
export function diskCatalog(root, folder, manifestName = "mail-release.json") {
  const files = [];
  const symlinks = [];
  const walk = (directory, prefix) => {
    let entries;
    try {
      entries = readdirSync(directory, { withFileTypes: true });
    } catch (error) {
      throw new Error(`cannot read release directory ${prefix}: ${error.message}`);
    }
    for (const entry of entries) {
      const relative = prefix + "/" + entry.name;
      if (entry.isFile()) {
        files.push(relative);
      } else if (entry.isDirectory()) {
        walk(join(directory, entry.name), relative);
      } else if (entry.isSymbolicLink()) {
        symlinks.push(relative);
      }
    }
  };
  walk(join(root, folder), folder);
  let plan;
  try {
    plan = JSON.parse(readFileSync(join(root, manifestName), "utf8"));
  } catch (error) {
    throw new Error(`cannot read release manifest ${manifestName}: ${error.message}`);
  }
  return {
    plan,
    files: files.sort(),
    symlinks,
    read: (file) => readFileSync(join(root, file)),
  };
}

function compareStrings(a, b) {
  if (a < b) return -1;
  if (a > b) return 1;
  return 0;
}

function compareBrokenRow(a, b) {
  return compareStrings(a.entry, b.entry) || compareStrings(a.ref ?? "", b.ref ?? "") || compareStrings(a.reason, b.reason);
}

function compareSriRow(a, b) {
  return compareStrings(a.entry, b.entry) || compareStrings(a.file, b.file) || compareStrings(a.reason, b.reason);
}

// Paths must be forward-slash relative paths rooted at the audited folder,
// with no empty/dot/traversal segments, NUL bytes or backslashes.
function safeRelPath(file, base) {
  if (typeof file !== "string" || file.length === 0) return null;
  if (file.charAt(0) === "/" || file.indexOf("\\") !== -1 || file.indexOf(String.fromCharCode(0)) !== -1) return null;
  const parts = file.split("/");
  if (parts[0] !== base) return null;
  for (const part of parts.slice(1)) {
    if (part === "" || part === "." || part === "..") return null;
  }
  return file;
}

const ALGORITHM_STRENGTH = { sha256: 1, sha384: 2, sha512: 3 };
const ALGORITHM_LENGTH = { sha256: 32, sha384: 48, sha512: 64 };

function parseIntegrity(value) {
  const tokens = [];
  const rawTokens = Array.isArray(value)
    ? value
    : typeof value === "string"
      ? value.split(/\s+/)
      : [];
  for (const token of rawTokens) {
    if (typeof token !== "string") continue;
    const match = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/.exec(token.trim());
    if (!match) continue;
    const algorithm = match[1];
    const base64 = match[2];
    let decoded;
    try {
      decoded = Buffer.from(base64, "base64");
    } catch {
      continue;
    }
    if (decoded.length !== ALGORITHM_LENGTH[algorithm]) continue;
    if (decoded.toString("base64") !== base64) continue; // require canonical standard Base64
    tokens.push({ algorithm, base64 });
  }
  return tokens;
}

function verifyIntegrity(entry, file, read) {
  const tokens = parseIntegrity(entry.integrity);
  const mandatoryStrong = entry.kind === "template" || entry.kind === "partial";
  const hasStrong = tokens.some((token) => token.algorithm === "sha384" || token.algorithm === "sha512");
  if (mandatoryStrong && !hasStrong) return "weak_or_missing_sri";
  if (tokens.length === 0) return null;
  let strongest = "sha256";
  for (const token of tokens) {
    if (ALGORITHM_STRENGTH[token.algorithm] > ALGORITHM_STRENGTH[strongest]) strongest = token.algorithm;
  }
  let bytes;
  try {
    bytes = read(file);
  } catch {
    return "missing_file";
  }
  const actual = cachedBase64Digest(bytes, strongest);
  const matched = tokens.some((token) => token.algorithm === strongest && token.base64 === actual);
  return matched ? null : "mismatch";
}

function addDependencyRefs(entry, field, targetKindById, addBroken) {
  const refs = entry[field];
  if (!Array.isArray(refs)) return;
  for (const ref of refs) {
    if (typeof ref !== "string" || ref === "") {
      addBroken(entry.key, typeof ref === "string" ? ref : String(ref), "missing_key");
    } else if (!targetKindById.has(ref)) {
      addBroken(entry.key, ref, "missing_key");
    }
  }
}

// Enumerates every simple directed cycle of the partial reference graph,
// canonicalised to start at the lexicographically smallest node.
function findImportCycles(entries) {
  const nodes = new Set();
  for (const entry of entries) {
    if (entry.kind === "template" || entry.kind === "partial") nodes.add(entry.key);
  }
  const adjacency = new Map();
  for (const entry of entries) {
    if (entry.kind !== "template" && entry.kind !== "partial") continue;
    const edges = new Set();
    if (Array.isArray(entry.partials)) {
      for (const ref of entry.partials) {
        if (typeof ref === "string" && nodes.has("partial:" + ref)) edges.add("partial:" + ref);
      }
    }
    adjacency.set(entry.key, [...edges].sort());
  }
  const canonicalCycles = new Set();
  for (const start of [...nodes].sort()) {
    const path = [start];
    const onPath = new Set([start]);
    const visit = (node) => {
      for (const next of adjacency.get(node) ?? []) {
        if (next === start) {
          canonicalCycles.add(JSON.stringify([...path, start]));
        } else if (!onPath.has(next) && next > start) {
          onPath.add(next);
          path.push(next);
          visit(next);
          path.pop();
          onPath.delete(next);
        }
      }
    };
    visit(start);
  }
  return [...canonicalCycles].map((serialized) => JSON.parse(serialized)).sort(compareCycleSequences);
}

function compareCycleSequences(a, b) {
  const length = Math.min(a.length, b.length);
  for (let i = 0; i < length; i++) {
    const comparison = compareStrings(a[i], b[i]);
    if (comparison !== 0) return comparison;
  }
  return a.length - b.length;
}

// --- source map secret tracing -------------------------------------------

const PRODUCT_RE = /\.(?:js|mjs|cjs|css)$/i;
const SECRET_PATTERNS = [
  ["aws_key", /\b(?:AKIA|ASIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA|APKA|ACCA)[0-9A-Z]{16}\b/g],
  ["github_token", /\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b/g],
  ["github_token", /\bgithub_pat_[A-Za-z0-9_]{82}\b/g],
  ["stripe_key", /\bsk_live_[A-Za-z0-9]{24,}\b/g],
  ["private_key", /-----BEGIN (?:[A-Z][A-Z ]*?)?PRIVATE KEY-----/g],
];

const VLQ_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const VLQ_DIGIT = new Map([...VLQ_ALPHABET].map((char, index) => [char, index]));

function readVlqValue(text, position) {
  let value = 0;
  let shift = 0;
  for (;;) {
    const char = text[position++];
    const digit = VLQ_DIGIT.get(char);
    if (digit === undefined) throw new Error("invalid VLQ digit");
    value += (digit & 0x1f) << shift;
    shift += 5;
    if ((digit & 0x20) === 0) break;
  }
  const negative = (value & 1) === 1;
  return { value: (value >> 1) * (negative ? -1 : 1), position };
}

// Decodes one v3 mappings string into absolute segments of a single map body.
function decodeMappings(mappings, offsetLine, offsetColumn) {
  const segments = [];
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;
  const lines = mappings.split(";");
  for (let lineIndex = 0; lineIndex < lines.length; lineIndex++) {
    let generatedColumn = 0;
    const line = lines[lineIndex];
    if (!line) continue;
    for (const segment of line.split(",")) {
      if (!segment) continue;
      let position = 0;
      const columnDelta = readVlqValue(segment, position);
      position = columnDelta.position;
      generatedColumn += columnDelta.value;
      if (position < segment.length) {
        const sourceDelta = readVlqValue(segment, position);
        position = sourceDelta.position;
        sourceIndex += sourceDelta.value;
        const lineDelta = readVlqValue(segment, position);
        position = lineDelta.position;
        originalLine += lineDelta.value;
        const columnDeltaOriginal = readVlqValue(segment, position);
        position = columnDeltaOriginal.position;
        originalColumn += columnDeltaOriginal.value;
        segments.push({
          generatedLine: offsetLine + lineIndex,
          generatedColumn: generatedColumn + (lineIndex === 0 ? offsetColumn : 0),
          sourceIndex,
          originalLine,
          originalColumn,
        });
      }
    }
  }
  return segments;
}

function normalizePosixPath(path) {
  const result = [];
  for (const part of path.split("/")) {
    if (part === "" || part === ".") continue;
    if (part === "..") {
      if (result.length > 0 && result[result.length - 1] !== "..") result.pop();
      else result.push("..");
    } else {
      result.push(part);
    }
  }
  return result.join("/");
}

function resolveSourcePath(sourceRoot, source) {
  if (typeof source !== "string") return "";
  if (!sourceRoot) return normalizePosixPath(source);
  return normalizePosixPath(sourceRoot + "/" + source);
}

// Finds the LAST sourceMappingURL declaration in a product (line or block
// comment, # or @ marker).
function lastSourceMappingUrl(text) {
  const declaration = /\/\/[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\r\n]+)|\/\*[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([\s\S]*?)\*\//g;
  let last = null;
  let match;
  while ((match = declaration.exec(text)) !== null) {
    const url = (match[1] !== undefined ? match[1] : match[2] ?? "").trim();
    if (url) last = url;
  }
  return last;
}

function parseInlineMap(url) {
  const comma = url.indexOf(",");
  if (comma === -1) return null;
  const metadata = url.slice(5, comma).toLowerCase();
  const payload = url.slice(comma + 1);
  const json = metadata.includes(";base64")
    ? Buffer.from(payload, "base64").toString("utf8")
    : decodeURIComponent(payload);
  return JSON.parse(json);
}

function loadDeclaredMap(url, productFile, read) {
  if (/^data:/i.test(url)) return parseInlineMap(url);
  if (/^[a-z][a-z0-9+.-]*:/i.test(url) || url.startsWith("//")) return null; // remote: no network reads
  const cleanUrl = url.split("?", 1)[0].split("#", 1)[0];
  const slash = productFile.lastIndexOf("/");
  const directory = slash === -1 ? "" : productFile.slice(0, slash + 1);
  const mapPath = normalizePosixPath(directory + cleanUrl);
  if (!mapPath.startsWith("mail/")) return null; // only maps inside the publish tree
  return JSON.parse(toBuffer(read(mapPath)).toString("utf8"));
}

function scanSourceContent(content, emit) {
  const newline = String.fromCharCode(10);
  const reported = new Set();
  for (const [kind, pattern] of SECRET_PATTERNS) {
    const regex = new RegExp(pattern.source, "g");
    let match;
    while ((match = regex.exec(content)) !== null) {
      const lineIndex = content.slice(0, match.index).split(newline).length - 1;
      const key = lineIndex + "|" + kind;
      if (!reported.has(key)) {
        reported.add(key);
        emit(lineIndex, kind);
      }
      if (match.index === regex.lastIndex) regex.lastIndex++;
    }
  }
}

function collectMapFindings(map, offset, genFile, rows) {
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const sourcesContent = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
  const sourceRoot = typeof map.sourceRoot === "string" ? map.sourceRoot : "";
  const segments = typeof map.mappings === "string"
    ? decodeMappings(map.mappings, offset?.line ?? 0, offset?.column ?? 0)
    : [];
  const earliestCoordinate = new Map();
  for (const segment of segments) {
    const key = segment.sourceIndex + "|" + segment.originalLine;
    const current = earliestCoordinate.get(key);
    if (!current || segment.generatedLine < current.genLine ||
      (segment.generatedLine === current.genLine && segment.generatedColumn < current.genCol)) {
      earliestCoordinate.set(key, { genLine: segment.generatedLine, genCol: segment.generatedColumn });
    }
  }
  for (let sourceIndex = 0; sourceIndex < sources.length; sourceIndex++) {
    const content = sourcesContent[sourceIndex];
    if (typeof content !== "string") continue;
    const originalSource = resolveSourcePath(sourceRoot, sources[sourceIndex]);
    scanSourceContent(content, (lineIndex, kind) => {
      const coordinate = earliestCoordinate.get(sourceIndex + "|" + lineIndex);
      if (!coordinate) return;
      rows.push({
        gen_file: genFile,
        gen_line: coordinate.genLine + 1,
        gen_col: coordinate.genCol + 1,
        orig_source: originalSource,
        orig_line: lineIndex + 1,
        kind,
      });
    });
  }
}

function compareFinding(a, b) {
  return compareStrings(a.gen_file, b.gen_file)
    || a.gen_line - b.gen_line
    || a.gen_col - b.gen_col
    || compareStrings(a.kind, b.kind)
    || compareStrings(a.orig_source, b.orig_source)
    || a.orig_line - b.orig_line;
}

function scanSecretFindings(files, read) {
  const rows = [];
  for (const file of files) {
    if (!PRODUCT_RE.test(file)) continue;
    let productText;
    try {
      productText = toBuffer(read(file)).toString("utf8");
    } catch {
      continue;
    }
    const mappingUrl = lastSourceMappingUrl(productText);
    if (!mappingUrl) continue;
    let map;
    try {
      map = loadDeclaredMap(mappingUrl, file, read);
    } catch {
      continue;
    }
    if (!map || typeof map !== "object") continue;
    try {
      if (Array.isArray(map.sections)) {
        for (const section of map.sections) {
          if (section && section.map) {
            collectMapFindings(section.map, section.offset ?? { line: 0, column: 0 }, file, rows);
          }
        }
      } else {
        collectMapFindings(map, { line: 0, column: 0 }, file, rows);
      }
    } catch {
      // A malformed map must not fail the whole release report.
    }
  }
  const unique = new Map();
  for (const row of rows) {
    const key = JSON.stringify(row);
    if (!unique.has(key)) unique.set(key, row);
  }
  return [...unique.values()].sort(compareFinding);
}

export function inspect(catalog, entries) {
  const { files = [], read, symlinks = [] } = catalog ?? {};
  const report = {
    ok: true,
    orphan_assets: [],
    broken_refs: [],
    sri_failures: [],
    import_cycles: [],
    secret_findings: [],
  };
  if (typeof read !== "function") throw new Error("audit catalog requires a read function");

  const brokenRefs = new Map();
  const addBrokenRef = (entry, ref, reason) => {
    const row = { entry, ref: ref ?? null, reason };
    brokenRefs.set(JSON.stringify(row), row);
  };
  const sriFailures = new Map();
  const addSriFailure = (row) => {
    const key = JSON.stringify(row);
    if (!sriFailures.has(key)) sriFailures.set(key, row);
  };

  const fileSet = new Set(files);
  const symlinkSet = new Set(symlinks);
  const partialById = new Map();
  const assetById = new Map();
  for (const entry of entries) {
    if (!entry.kind && typeof entry.key === "string") entry.kind = entry.key.split(":", 1)[0];
    if (entry.kind === "partial") partialById.set(entry.id ?? entry.key, entry);
    if (entry.kind === "asset") assetById.set(entry.id ?? entry.key, entry);
  }

  for (const entry of entries) {
    const base = typeof entry.prefix === "string" ? entry.prefix.replace(/\/+$/, "") : "mail";
    const file = entry.file;
    if (typeof file !== "string" || safeRelPath(file, base) === null) {
      addBrokenRef(entry.key, typeof file === "string" ? file : (file ?? null), "invalid_path");
      continue;
    }
    if (symlinkSet.has(file)) {
      addBrokenRef(entry.key, file, "invalid_path");
      continue;
    }
    if (!fileSet.has(file)) {
      addBrokenRef(entry.key, file, "missing_file");
      continue;
    }
    const reason = verifyIntegrity(entry, file, read);
    if (reason) addSriFailure({ entry: entry.key, file, reason });
  }

  for (const entry of entries) {
    addDependencyRefs(entry, "partials", partialById, addBrokenRef);
    addDependencyRefs(entry, "assets", assetById, addBrokenRef);
  }

  report.broken_refs = [...brokenRefs.values()].sort(compareBrokenRow);
  report.sri_failures = [...sriFailures.values()].sort(compareSriRow);
  report.orphan_assets = files
    .filter((file) => !file.endsWith(".map") && !entries.some((entry) => entry.file === file))
    .sort();
  report.import_cycles = findImportCycles(entries);
  report.secret_findings = scanSecretFindings(files, read);
  return report;
}
