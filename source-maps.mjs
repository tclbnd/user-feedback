// Decode ECMA-426 source maps and locate synthetic credential markers.
import { posix } from "node:path";

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const MAX_DEPTH = 10;

function decodeVlqValue(segment, index) {
  let value = 0;
  let shift = 0;
  let i = index;
  for (;;) {
    const digit = B64.indexOf(segment.charAt(i));
    if (digit < 0) throw new Error("invalid source map mapping");
    i += 1;
    value |= (digit & 31) << shift;
    if ((digit & 32) === 0) break;
    shift += 5;
  }
  const magnitude = value >> 1;
  return { value: (value & 1) !== 0 ? -magnitude : magnitude, next: i };
}

export function decodeMappings(mappings) {
  const segments = [];
  let generatedLine = 0;
  let generatedColumn = 0;
  let sourceIndex = 0;
  let sourceLine = 0;
  let sourceColumn = 0;
  for (const line of String(mappings).split(";")) {
    generatedColumn = 0;
    if (line === "") {
      generatedLine += 1;
      continue;
    }
    for (const segment of line.split(",")) {
      if (segment === "") continue;
      const fields = [];
      let cursor = 0;
      while (cursor < segment.length) {
        const decoded = decodeVlqValue(segment, cursor);
        fields.push(decoded.value);
        cursor = decoded.next;
      }
      generatedColumn += fields[0];
      const record = { generatedLine, generatedColumn };
      if (fields.length >= 4) {
        sourceIndex += fields[1];
        sourceLine += fields[2];
        sourceColumn += fields[3];
        record.sourceIndex = sourceIndex;
        record.sourceLine = sourceLine;
        record.sourceColumn = sourceColumn;
      }
      segments.push(record);
    }
    generatedLine += 1;
  }
  return segments;
}

function lastMappingUrl(code) {
  let found = null;
  const lines = String(code).split(/\r?\n/);
  for (const line of lines) {
    const match = /^[ \t]*\/\/[#@][ \t]*sourceMappingURL=(\S+)[ \t]*$/.exec(line);
    if (match) found = match[1];
  }
  return found;
}

function withoutQueryAndFragment(ref) {
  let path = ref;
  const hash = path.indexOf("#");
  if (hash >= 0) path = path.slice(0, hash);
  const query = path.indexOf("?");
  if (query >= 0) path = path.slice(0, query);
  return path;
}

function parseDataMap(ref) {
  const comma = ref.indexOf(",");
  if (comma < 0) return null;
  const metadata = ref.slice(5, comma);
  const body = ref.slice(comma + 1);
  try {
    if (/base64/i.test(metadata)) {
      return JSON.parse(Buffer.from(body, "base64").toString("utf8"));
    }
    return JSON.parse(decodeURIComponent(body));
  } catch {
    return null;
  }
}

function resolveMapReference(ref, baseDir, read, depth) {
  if (depth > MAX_DEPTH) return null;
  if (ref !== null && typeof ref === "object") {
    return ref && ref.version === 3 ? { map: ref, dir: baseDir } : null;
  }
  if (typeof ref !== "string" || ref === "") return null;
  if (ref.indexOf("data:") === 0) {
    const map = parseDataMap(ref);
    return map && map.version === 3 ? { map, dir: baseDir } : null;
  }
  const relative = withoutQueryAndFragment(ref);
  if (relative === "") return null;
  const mapPath = posix.normalize(posix.join(baseDir, relative));
  const bytes = read(mapPath);
  if (!bytes) return null;
  let map;
  try {
    map = JSON.parse(bytes.toString("utf8"));
  } catch {
    return null;
  }
  if (!map || map.version !== 3) return null;
  return { map, dir: posix.dirname(mapPath) };
}

function markerPosition(content, matchIndex) {
  const before = content.slice(0, matchIndex);
  const line = before.split("\n").length - 1;
  const lineStart = before.lastIndexOf("\n") + 1;
  return { line, column: matchIndex - lineStart };
}

function sourceFileName(map, sourceIndex) {
  const name = Array.isArray(map.sources) ? map.sources[sourceIndex] : undefined;
  if (typeof name !== "string") return "";
  const root = typeof map.sourceRoot === "string" ? map.sourceRoot : "";
  return root === "" ? name : posix.join(root, name);
}

function locateInLeaf(map, offsetLine, offsetColumn, marker, generatedFile, findings) {
  if (typeof map.mappings !== "string" || !Array.isArray(map.sourcesContent)) return;
  let segments;
  try {
    segments = decodeMappings(map.mappings);
  } catch {
    return;
  }
  for (let sourceIndex = 0; sourceIndex < map.sourcesContent.length; sourceIndex += 1) {
    const content = map.sourcesContent[sourceIndex];
    if (typeof content !== "string") continue;
    const matches = [...content.matchAll(marker)];
    for (const match of matches) {
      const index = match.index ?? 0;
      const original = markerPosition(content, index);
      let bestSourceColumn = null;
      let bestGenLine = 0;
      let bestGenColumn = 0;
      let found = false;
      for (const segment of segments) {
        if (segment.sourceIndex !== sourceIndex) continue;
        if (segment.sourceLine !== original.line) continue;
        if (segment.sourceColumn === undefined || segment.sourceColumn > original.column) continue;
        const genLine = segment.generatedLine + offsetLine;
        const genColumn = segment.generatedColumn + (segment.generatedLine === 0 ? offsetColumn : 0);
        if (!found
          || segment.sourceColumn > bestSourceColumn
          || (segment.sourceColumn === bestSourceColumn
            && (genLine < bestGenLine || (genLine === bestGenLine && genColumn < bestGenColumn)))) {
          found = true;
          bestSourceColumn = segment.sourceColumn;
          bestGenLine = genLine;
          bestGenColumn = genColumn;
        }
      }
      if (!found) continue;
      findings.push({
        generated: { file: generatedFile, line: bestGenLine + 1, column: bestGenColumn + 1 },
        original: { file: sourceFileName(map, sourceIndex), line: original.line + 1, column: original.column + 1 },
        kind: match[1].toLowerCase(),
      });
    }
  }
}

function walkMap(resolved, offsetLine, offsetColumn, read, marker, generatedFile, findings, depth) {
  const map = resolved.map;
  if (Array.isArray(map.sections) && map.sections.length > 0) {
    for (const section of map.sections) {
      if (!section || typeof section !== "object") continue;
      const offset = section.offset && typeof section.offset === "object" ? section.offset : {};
      const sectionLine = typeof offset.line === "number" && Number.isFinite(offset.line) ? offset.line : 0;
      const sectionColumn = typeof offset.column === "number" && Number.isFinite(offset.column) ? offset.column : 0;
      const child = resolveMapReference(section.map, resolved.dir, read, depth + 1);
      if (!child) continue;
      walkMap(child, offsetLine + sectionLine, offsetColumn + sectionColumn, read, marker, generatedFile, findings, depth + 1);
    }
    return;
  }
  locateInLeaf(map, offsetLine, offsetColumn, marker, generatedFile, findings);
}

export function locate(file, code, read, marker) {
  const reference = lastMappingUrl(code);
  if (reference === null) return [];
  const rootDir = posix.dirname(file);
  const root = resolveMapReference(reference, rootDir, read, 0);
  if (!root) return [];
  const findings = [];
  walkMap(root, 0, 0, read, marker, file, findings, 0);
  return findings;
}
