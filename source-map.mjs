import { posix } from "node:path";

const BASE64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const BASE64_RE = /^[A-Za-z0-9+/]*={0,2}$/;

// Decode one Base64 VLQ segment into its integer fields.
function decodeSegment(segment) {
  const out = [];
  let value = 0;
  let shift = 0;
  for (const character of segment) {
    const digit = BASE64.indexOf(character);
    if (digit < 0) throw new Error("invalid base64 digit");
    value += (digit & 31) * 2 ** shift;
    if (digit & 32) {
      shift += 5;
    } else {
      out.push(value & 1 ? -(value >> 1) : value >> 1);
      shift = 0;
      value = 0;
    }
  }
  if (shift) throw new Error("incomplete vlq segment");
  return out;
}

function resolveSource(baseFile, sourceRoot, source) {
  let target = source;
  if (sourceRoot) {
    target = source
      ? posix.join(sourceRoot.replace(/^\/+/, ""), source)
      : sourceRoot;
  }
  if (!target) return null;
  if (/^[a-z][a-z0-9+.-]*:/i.test(target) || target.startsWith("//")) return null;
  const normalized = posix
    .join(posix.dirname(baseFile), target)
    .replace(/^\/+/, "");
  const parts = normalized.split("/");
  if (parts.some(part => part === ".." || part === ".")) return null;
  return normalized;
}

// Parse a flat version 3 mappings string into per-line decoded segments.
function parseMappings(mappings, sources, names, baseFile, sourceRoot, offset) {
  const lines = mappings.split(";");
  const result = [];
  let source = 0;
  let originalLine = 0;
  let originalColumn = 0;
  let name = 0;
  lines.forEach((line, lineIndex) => {
    const segments = [];
    let generated = lineIndex === 0 ? offset.column : 0;
    if (line.length) {
      for (const raw of line.split(",")) {
        if (!raw) throw new Error("empty mapping segment");
        const fields = decodeSegment(raw);
        generated += fields[0];
        if (fields.length === 1) {
          segments.push({ generated, original: null });
          continue;
        }
        if (fields.length < 4) throw new Error("malformed mapping segment");
        source += fields[1];
        originalLine += fields[2];
        originalColumn += fields[3];
        if (fields.length >= 5) name += fields[4];
        if (source < 0 || source >= sources.length) throw new Error("source index out of range");
        const resolved = resolveSource(baseFile, sourceRoot, sources[source]);
        const original = {
          source: resolved,
          line: originalLine,
          column: originalColumn,
        };
        if (fields.length >= 5 && name >= 0 && name < names.length) {
          original.name = names[name];
        }
        segments.push({ generated, original });
      }
    }
    result.push({ line: lineIndex + offset.line, segments });
  });
  return result;
}

function parseMap(map, baseFile, offset = { line: 0, column: 0 }) {
  if (!map || typeof map !== "object") throw new Error("map is not an object");
  if (map.version === 3) {
    return parseFlat(map, baseFile, offset);
  }
  if (map.version === 4 || (Array.isArray(map.sections) && map.version === undefined)) {
    // Indexed map: ordered sections, each with its own generated offset and
    // an independent VLQ state machine.
    if (map.sections.length === 0) throw new Error("indexed map has no sections");
    const merged = [];
    for (const section of map.sections) {
      if (!section || typeof section !== "object" || !section.offset ||
          typeof section.offset.line !== "number" ||
          typeof section.offset.column !== "number" || !section.map) {
        throw new Error("malformed indexed map section");
      }
      const nested = parseFlat(section.map, baseFile, section.offset);
      merged.push(...nested);
    }
    merged.sort((a, b) => a.line - b.line);
    return merged;
  }
  throw new Error("unrecognized source map version");
}

function parseFlat(map, baseFile, offset) {
  if (typeof map.mappings !== "string" || !Array.isArray(map.sources)) {
    throw new Error("malformed flat source map");
  }
  const sourceRoot = typeof map.sourceRoot === "string" ? map.sourceRoot : "";
  const names = Array.isArray(map.names) ? map.names : [];
  return parseMappings(map.mappings, map.sources, names, baseFile, sourceRoot, offset);
}

function loadMapUrl(text, file, read) {
  const match = /\/\/[#@]\s*sourceMappingURL=(\S+)/u.exec(text);
  if (!match) return null;
  const ref = match[1].trim();
  if (/^[a-z][a-z0-9+.-]*:/i.test(ref) || ref.startsWith("//")) {
    throw new Error("external source map references must stay inside the package");
  }
  if (ref.startsWith("data:")) {
    const comma = ref.indexOf(",");
    const header = ref.slice(5, comma);
    const payload = ref.slice(comma + 1);
    if (!/application\/json/i.test(header) || !/;base64/i.test(header)) {
      throw new Error("only base64 json inline maps are supported");
    }
    if (!BASE64_RE.test(payload)) throw new Error("malformed inline map payload");
    return JSON.parse(Buffer.from(payload, "base64").toString("utf8"));
  }
  if (ref.includes("?") || ref.includes("#") || ref.includes("\\")) {
    throw new Error("unsupported source map reference");
  }
  const local = posix.join(posix.dirname(file), ref);
  if (local.split("/").some(part => part === ".." || part === ".")) {
    throw new Error("source map escapes the package");
  }
  const contents = read(local);
  if (contents === null || contents === undefined) {
    throw new Error("source map is not part of the package");
  }
  return JSON.parse(contents);
}

export function mapFor(text, file, read) {
  const map = loadMapUrl(text, file, read);
  if (!map) return null;
  return parseMap(map, file);
}

// Find the nearest segment at or before the generated position (ECMA-426).
export function originalAt(map, line, column) {
  if (!map) return null;
  let found = null;
  for (const group of map) {
    if (group.line > line) break;
    if (group.line !== line) continue;
    for (const segment of group.segments) {
      if (segment.generated > column) break;
      found = segment.original;
    }
  }
  return found;
}
