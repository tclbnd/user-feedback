// 构建产物映射逆向定位与发布清单审计。
import fs from "node:fs";
import path from "node:path";

const CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const DIGIT = new Int8Array(128).fill(-1);
for (let i = 0; i < CHARS.length; i += 1) DIGIT[CHARS.charCodeAt(i)] = i;

const MARKER_SOURCE = "(?:CFG_TOKEN_|INTERNAL_KEY_|PRIVATE_ENDPOINT_)[A-Za-z0-9_]+";
const MAP_REF = /(?:\/\/|\/\*)[#@]\s*sourceMappingURL=([^\s'"]+)/g;
const CHUNK_EXT = /\.(?:js|mjs|cjs|css)$/;
const PUBLIC_PREFIX = /^(?:PUBLIC_|NEXT_PUBLIC_)/;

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
  return { value: Math.floor(value / 2), next: i };
}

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
      srcIdx = 0;
      origLine = 0;
      origCol = 0;
      nameIdx = 0;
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

export function buildIndex(map) {
  const byLine = new Map();
  const leaks = [];
  const inner = map || {};
  const sources = (inner.sources || []).map((s) => resolveSource(inner.sourceRoot, s));
  const names = inner.names || [];
  const contents = inner.sourcesContent || [];
  for (let k = 0; k < sources.length; k += 1) {
    if (typeof contents[k] === "string" && contents[k] !== "") leaks.push(sources[k]);
  }
  const decoded = decodeMappings(typeof inner.mappings === "string" ? inner.mappings : "");
  for (let ln = 0; ln < decoded.length; ln += 1) {
    const bucket = [];
    for (const seg of decoded[ln]) {
      if (seg.srcIdx < 0) continue;
      bucket.push({
        genCol: seg.genCol,
        source: sources[seg.srcIdx] === undefined ? null : sources[seg.srcIdx],
        origLine: seg.origLine,
        origCol: seg.origCol,
        name: seg.nameIdx >= 0 && names[seg.nameIdx] !== undefined ? names[seg.nameIdx] : null,
      });
    }
    if (bucket.length > 0) byLine.set(ln, bucket);
  }
  return { byLine, indexed: false, leaks, sections: 1 };
}

export function lookup(index, line, col) {
  const bucket = index.byLine.get(line);
  if (!bucket || bucket.length === 0) return null;
  let found = null;
  for (const seg of bucket) {
    if (seg.genCol <= col) found = seg;
  }
  return found;
}

// 命中位置换算：从文件开头重新切出前缀再数行列。
function positionOf(text, offset) {
  const prefix = text.slice(0, offset);
  const rows = prefix.split("\n");
  return { line: rows.length - 1, col: rows[rows.length - 1].length };
}

export function scanMarkers(text) {
  const re = new RegExp(MARKER_SOURCE, "g");
  const out = [];
  let m = re.exec(text);
  while (m) {
    const at = positionOf(text, m.index);
    out.push({ marker: m[0], line: at.line, col: at.col });
    m = re.exec(text);
  }
  return out;
}

function findMapRef(text) {
  MAP_REF.lastIndex = 0;
  let last = null;
  let m = MAP_REF.exec(text);
  while (m) {
    last = m[1];
    m = MAP_REF.exec(text);
  }
  if (last === null) return null;
  let url = last.replace(/\*\/\s*$/, "");
  try {
    url = decodeURIComponent(url);
  } catch {
    /* 保留原样 */
  }
  return { inline: false, url: url.split("?")[0].split("#")[0] };
}

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}

export function auditBuild(distDir) {
  const dir = path.resolve(distDir);
  const entries = fs.readdirSync(dir).filter((f) => CHUNK_EXT.test(f)).sort();
  const manifest = readJson(path.join(dir, "manifest.json"));
  const mode = manifest && typeof manifest.mode === "string" ? manifest.mode : "production";
  const traces = [];
  const issues = [];
  const counts = { external: 0, inline: 0, indexed: 0 };
  const digestsChecked = 0;

  for (const file of entries) {
    const full = path.join(dir, file);
    const text = fs.readFileSync(full, "utf8");
    const ref = findMapRef(text);
    let map = null;
    if (ref) {
      counts.external += 1;
      if (mode === "production") issues.push({ kind: "map_pointer_published", target: file, detail: ref.url });
      const target = path.resolve(path.dirname(full), ref.url);
      if (fs.existsSync(target)) {
        map = readJson(target);
        if (map === null) issues.push({ kind: "map_unreadable", target: file, detail: ref.url });
      } else {
        issues.push({ kind: "map_missing", target: file, detail: ref.url });
      }
    }
    if (!map) continue;
    const leaks = buildIndex(map).leaks;
    if (leaks.length > 0) {
      issues.push({ kind: "sources_content_published", target: file, detail: `${leaks.length} source(s)` });
    }
    for (const hit of scanMarkers(text)) {
      // 逐处命中按映射表取前驱段。
      const seg = lookup(buildIndex(map), hit.line, hit.col);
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
      if (!fs.existsSync(path.join(dir, name))) {
        issues.push({ kind: "chunk_missing", target: name, detail: "declared in release manifest" });
        continue;
      }
      if (typeof chunk.integrity !== "string" || chunk.integrity === "") {
        issues.push({ kind: "integrity_absent", target: name, detail: "no digest declared" });
      }
    }
    const allow = manifest["env-allowlist"] || manifest.envAllowlist || [];
    for (const key of allow) {
      if (typeof key === "string" && !PUBLIC_PREFIX.test(key)) {
        issues.push({ kind: "env_private_key", target: key, detail: "not a public prefix" });
      }
    }
  }

  traces.sort((a, b) => a.chunk.localeCompare(b.chunk) || a.genLine - b.genLine || a.genColumn - b.genColumn);
  issues.sort((a, b) => a.kind.localeCompare(b.kind) || a.target.localeCompare(b.target) || a.detail.localeCompare(b.detail));
  return { ok: true, chunks: entries.length, maps: counts, digestsChecked, traces, issues };
}
