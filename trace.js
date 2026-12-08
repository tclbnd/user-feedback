// 构建产物映射逆向定位与发布清单审计（Source Map v3 / 索引映射 / 内联映射）。
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";

const CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const DIGIT = new Int8Array(128).fill(-1);
for (let i = 0; i < CHARS.length; i += 1) DIGIT[CHARS.charCodeAt(i)] = i;

const MARKER_SOURCE = "(?:CFG_TOKEN_|INTERNAL_KEY_|PRIVATE_ENDPOINT_)[A-Za-z0-9_]+";
const MARKER_RE = new RegExp(MARKER_SOURCE, "g");
// 同时识别 // 与 /* 两种注释形态的 sourceMappingURL 指引，允许 # / @ 与空白差异。
const MAP_REF_RE = /(?:\/\/|\/\*)[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*/g;
const CHUNK_EXT = /\.(?:js|mjs|cjs|css)$/;
const PUBLIC_PREFIX = /^(?:PUBLIC_|NEXT_PUBLIC_)/;

// 读取一个 VLQ 字段，返回带符号增量与下一位置。
function readField(text, start) {
  let shift = 0;
  let value = 0;
  let digit = 0;
  let i = start;
  do {
    const code = i < text.length ? text.charCodeAt(i) : -1;
    digit = code >= 0 && code < 128 ? DIGIT[code] : -1;
    if (digit < 0) throw new Error(`invalid mapping field at offset ${i}`);
    value += (digit & 31) * 2 ** shift;
    shift += 5;
    i += 1;
  } while (digit & 32);
  // VLQ：最低位为符号位，其余为绝对值。
  const signed = value & 1 ? -(value >> 1) : value >> 1;
  return { value: signed, next: i };
}

// 解码 mappings。genCol 在每个 ';' 后归零；srcIdx/origLine/origCol/nameIdx
// 按 Source Map 规范跨行跨段持续累积，支持负增量回退。
export function decodeMappings(mappings) {
  const lines = [];
  let current = [];
  let i = 0;
  const n = mappings.length;
  let genCol = 0;
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let nameIdx = 0;
  while (i < n) {
    const ch = mappings[i];
    if (ch === ";") {
      lines.push(current);
      current = [];
      genCol = 0;
      i += 1;
      continue;
    }
    if (ch === ",") {
      i += 1;
      continue;
    }
    const fields = [];
    while (i < n && mappings[i] !== "," && mappings[i] !== ";") {
      const got = readField(mappings, i);
      fields.push(got.value);
      i = got.next;
    }
    if (fields.length === 0) continue;
    genCol += fields[0];
    const seg = { genCol, srcIdx: -1, origLine: -1, origCol: -1, nameIdx: -1 };
    if (fields.length >= 4) {
      srcIdx += fields[1];
      origLine += fields[2];
      origCol += fields[3];
      seg.srcIdx = srcIdx;
      seg.origLine = origLine;
      seg.origCol = origCol;
      if (fields.length >= 5) {
        nameIdx += fields[4];
        seg.nameIdx = nameIdx;
      }
    }
    current.push(seg);
  }
  lines.push(current);
  return lines;
}

// 规范化路径：折叠 '.'、'..' 与重复 '/'，保留 scheme:// 前缀。
function collapse(raw) {
  const scheme = /^([A-Za-z][A-Za-z0-9+.-]*:\/\/)(.*)$/.exec(raw);
  if (scheme) return scheme[1] + collapse(scheme[2]);
  const absolute = raw.startsWith("/");
  const parts = [];
  for (const part of raw.split("/")) {
    if (part === "" || part === ".") continue;
    if (part === "..") {
      if (parts.length > 0 && parts[parts.length - 1] !== "..") parts.pop();
      else parts.push("..");
      continue;
    }
    parts.push(part);
  }
  return (absolute ? "/" : "") + parts.join("/");
}

export function resolveSource(sourceRoot, source) {
  if (typeof source !== "string" || source === "") return null;
  if (/^[A-Za-z][A-Za-z0-9+.-]*:/.test(source) || source.startsWith("/")) return collapse(source);
  const root = typeof sourceRoot === "string" ? sourceRoot.replace(/\/+$/, "") : "";
  return collapse(root === "" ? source : `${root}/${source}`);
}

// 把一张标准 Source Map（或索引映射的某个 section）展开到统一的生成行桶中。
// offLine/offCol 为 section.offset；列偏移只作用于该段第一行。
function addStandardMap(index, map, offLine, offCol) {
  const inner = map || {};
  const sources = (inner.sources || []).map((s) => resolveSource(inner.sourceRoot, s));
  const names = inner.names || [];
  const contents = inner.sourcesContent || [];
  for (let k = 0; k < sources.length; k += 1) {
    if (typeof contents[k] === "string" && contents[k] !== "") index.leaks.push(sources[k]);
  }
  const decoded = decodeMappings(typeof inner.mappings === "string" ? inner.mappings : "");
  for (let ln = 0; ln < decoded.length; ln += 1) {
    const lineNo = offLine + ln;
    let bucket = index.byLine.get(lineNo);
    if (!bucket) {
      bucket = [];
      index.byLine.set(lineNo, bucket);
    }
    const columnShift = ln === 0 ? offCol : 0;
    for (const seg of decoded[ln]) {
      if (seg.srcIdx < 0) continue; // 仅生成列的 1 段元组不参与溯源
      bucket.push({
        genCol: seg.genCol + columnShift,
        source: sources[seg.srcIdx] === undefined ? null : sources[seg.srcIdx],
        origLine: seg.origLine,
        origCol: seg.origCol,
        name: seg.nameIdx >= 0 && names[seg.nameIdx] !== undefined ? names[seg.nameIdx] : null,
      });
    }
  }
}

export function buildIndex(map) {
  const index = { byLine: new Map(), leaks: [], indexed: false, sections: 1 };
  if (map && Array.isArray(map.sections) && map.sections.length > 0) {
    index.indexed = true;
    index.sections = map.sections.length;
    for (const section of map.sections) {
      const offset = (section && section.offset) || {};
      addStandardMap(index, section.map || {}, offset.line | 0, offset.column | 0);
    }
  } else {
    addStandardMap(index, map || {}, 0, 0);
  }
  for (const bucket of index.byLine.values()) {
    bucket.sort((a, b) => a.genCol - b.genCol);
  }
  return index;
}

// 取生成行上列号不超过 col 的最后一个带源信息段（桶内 genCol 升序，二分）。
export function lookup(index, line, col) {
  const bucket = index.byLine.get(line);
  if (!bucket || bucket.length === 0) return null;
  let lo = 0;
  let hi = bucket.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (bucket[mid].genCol <= col) lo = mid + 1;
    else hi = mid;
  }
  return lo > 0 ? bucket[lo - 1] : null;
}

// 一次线性扫描建立行首表，再把每个命中换算为 0 基行列，避免逐命中切前缀。
export function scanMarkers(text) {
  const lineStart = [0];
  for (let i = 0; i < text.length; i += 1) {
    if (text.charCodeAt(i) === 10) lineStart.push(i + 1);
  }
  const out = [];
  MARKER_RE.lastIndex = 0;
  let line = 0;
  let m = MARKER_RE.exec(text);
  while (m) {
    const at = m.index;
    while (line + 1 < lineStart.length && lineStart[line + 1] <= at) line += 1;
    out.push({ marker: m[0], line, col: at - lineStart[line] });
    m = MARKER_RE.exec(text);
  }
  return out;
}

// 找到文件中最后一处 sourceMappingURL 指引并分类为 inline / external。
export function findMapRef(text) {
  MAP_REF_RE.lastIndex = 0;
  let raw = null;
  let m = MAP_REF_RE.exec(text);
  while (m) {
    let i = m.index + m[0].length;
    let quote = "";
    if (text[i] === '"' || text[i] === "'") {
      quote = text[i];
      i += 1;
    }
    const start = i;
    if (quote) {
      while (i < text.length && text[i] !== quote) i += 1;
    } else {
      while (i < text.length) {
        const c = text[i];
        if (c === " " || c === "\t" || c === "\r" || c === "\n") break;
        if (c === "*" && text[i + 1] === "/") break;
        i += 1;
      }
    }
    raw = text.slice(start, i);
    m = MAP_REF_RE.exec(text);
  }
  if (raw === null) return null;
  raw = raw.replace(/\*+\/$/, "");
  let decoded = raw;
  try {
    decoded = decodeURIComponent(raw);
  } catch {
    decoded = raw;
  }
  if (/^data:/i.test(decoded) || /^data:/i.test(raw)) {
    return { kind: "inline", url: decoded, data: decoded };
  }
  return { kind: "external", url: decoded.split("?")[0].split("#")[0] };
}

function parseDataMap(dataUrl) {
  const comma = dataUrl.indexOf(",");
  if (comma < 0) throw new Error("malformed data map url");
  const meta = dataUrl.slice(0, comma);
  const payload = dataUrl.slice(comma + 1);
  let jsonText;
  if (/;base64/i.test(meta)) {
    jsonText = Buffer.from(payload, "base64").toString("utf8");
  } else {
    jsonText = decodeURIComponent(payload);
  }
  return JSON.parse(jsonText);
}

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}

function compareText(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

export function auditBuild(distDir) {
  const dir = path.resolve(distDir);
  const entries = fs.readdirSync(dir).filter((f) => CHUNK_EXT.test(f)).sort();
  const manifest = readJson(path.join(dir, "manifest.json"));
  const mode = manifest && typeof manifest.mode === "string" ? manifest.mode : "production";
  const traces = [];
  const issues = [];
  const counts = { external: 0, inline: 0, indexed: 0 };
  let digestsChecked = 0;

  for (const file of entries) {
    const full = path.join(dir, file);
    const text = fs.readFileSync(full, "utf8");
    const ref = findMapRef(text);
    let map = null;
    if (ref) {
      if (ref.kind === "inline") {
        counts.inline += 1;
        try {
          map = parseDataMap(ref.data);
        } catch {
          map = null;
          issues.push({ kind: "map_unreadable", target: file, detail: "data:inline source map" });
        }
      } else {
        counts.external += 1;
        if (mode === "production") {
          issues.push({ kind: "map_pointer_published", target: file, detail: ref.url });
        }
        const target = path.resolve(path.dirname(full), ref.url);
        if (fs.existsSync(target)) {
          map = readJson(target);
          if (map === null) {
            issues.push({ kind: "map_unreadable", target: file, detail: ref.url });
          }
        } else {
          issues.push({ kind: "map_missing", target: file, detail: ref.url });
        }
      }
    }
    if (!map) continue;

    // 每个产物只解码/建索引一次，所有命中复用同一张表。
    const index = buildIndex(map);
    if (index.indexed) counts.indexed += 1;
    if (index.leaks.length > 0) {
      issues.push({
        kind: "sources_content_published",
        target: file,
        detail: `${index.leaks.length} source(s)`,
      });
    }
    for (const hit of scanMarkers(text)) {
      const seg = lookup(index, hit.line, hit.col);
      traces.push({
        chunk: file,
        marker: hit.marker,
        genLine: hit.line + 1,
        genColumn: hit.col + 1,
        originalSource: seg ? seg.source : null,
        originalLine: seg ? seg.origLine + 1 : 0,
        originalColumn: seg ? seg.origCol + 1 : 0,
        originalName: seg ? seg.name : null,
      });
    }
  }

  if (manifest) {
    for (const chunk of manifest.chunks || []) {
      const name = chunk && chunk.file;
      if (typeof name !== "string") continue;
      const chunkPath = path.join(dir, name);
      if (!fs.existsSync(chunkPath)) {
        issues.push({ kind: "chunk_missing", target: name, detail: "declared in release manifest" });
        continue;
      }
      if (typeof chunk.integrity !== "string" || chunk.integrity === "") {
        issues.push({ kind: "integrity_absent", target: name, detail: "no digest declared" });
        continue;
      }
      digestsChecked += 1;
      const actual = `sha384-${crypto.createHash("sha384").update(fs.readFileSync(chunkPath)).digest("base64")}`;
      if (actual !== chunk.integrity) {
        issues.push({ kind: "integrity_mismatch", target: name, detail: actual });
      }
    }
    const allow = manifest["env-allowlist"] || manifest.envAllowlist || [];
    if (Array.isArray(allow)) {
      for (const key of allow) {
        if (typeof key === "string" && !PUBLIC_PREFIX.test(key)) {
          issues.push({ kind: "env_private_key", target: key, detail: "not a public prefix" });
        }
      }
    }
  }

  traces.sort((a, b) =>
    compareText(a.chunk, b.chunk) || a.genLine - b.genLine || a.genColumn - b.genColumn);
  issues.sort((a, b) =>
    compareText(a.kind, b.kind) || compareText(a.target, b.target) || compareText(a.detail, b.detail));
  return { ok: true, chunks: entries.length, maps: counts, digestsChecked, traces, issues };
}
