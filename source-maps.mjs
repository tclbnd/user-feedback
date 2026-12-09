import { posix } from "node:path";
import { compare, object } from "./presentation.mjs";

const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const digits = new Int8Array(128).fill(-1);
for (let i = 0; i < alphabet.length; i++) digits[alphabet.charCodeAt(i)] = i;

function segmentValues(segment) {
  const values = [];
  let value = 0;
  let multiplier = 1;
  for (let offset = 0; offset < segment.length; offset++) {
    const digit = digits[segment.charCodeAt(offset)];
    if (digit === undefined || digit < 0) return null;
    value += (digit & 31) * multiplier;
    if (value > 0xffffffff) return null;
    if (digit & 32) {
      multiplier *= 32;
      if (multiplier > 2 ** 30) return null;
    } else {
      const half = Math.floor(value / 2);
      values.push(value === 1 ? -2147483648 : value % 2 ? -half : half);
      value = 0;
      multiplier = 1;
    }
  }
  return multiplier === 1 && [1, 4, 5].includes(values.length) ? values : null;
}

const absoluteSource = /^(?:[a-z][a-z0-9+.-]*:|\/)/i;
function sourceName(root, source) {
  if (absoluteSource.test(source) || typeof root !== "string" || !root) return source;
  const directory = root.endsWith("/") ? root : root + "/";
  if (absoluteSource.test(directory) && !directory.startsWith("/")) {
    try {
      return new URL(source, directory).href;
    } catch {
      return directory + source;
    }
  }
  if (directory.startsWith("//")) {
    try {
      return new URL(source, "https:" + directory).href.slice(6);
    } catch {
      return directory + source;
    }
  }
  return posix.normalize(directory + source);
}

const signatures = [
  ["aws_key", /\b(?:AKIA|ASIA)[A-Z0-9]{16}\b/],
  ["github_token", /\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b/],
  ["stripe_key", /\bsk_live_[A-Za-z0-9]{16,}\b/],
  ["private_key", /-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----/],
];
function relevantLines(content) {
  const found = new Map();
  if (typeof content !== "string") return found;
  const lines = content.split(/\r\n|[\n\r\u2028\u2029]/);
  for (const [line, text] of lines.entries()) {
    const kinds = signatures.filter(([, test]) => test.test(text)).map(([kind]) => kind);
    if (kinds.length) found.set(line, kinds);
  }
  return found;
}

function parseMap(text) {
  if (text === null) return null;
  try {
    return JSON.parse(text.replace(/^\ufeff/, ""));
  } catch {
    return null;
  }
}

function load(reference, from, read) {
  if (/^data:/i.test(reference)) {
    const match = /^data:application\/json(?:;charset=[\w-]+)?(;base64)?,(.*)$/i.exec(reference);
    if (!match) return null;
    try {
      const json = match[1] ? Buffer.from(match[2], "base64").toString("utf8") : decodeURIComponent(match[2]);
      return { map: parseMap(json), from, external: false };
    } catch {
      return null;
    }
  }
  let relative;
  try {
    relative = decodeURIComponent(reference.split(/[?#]/, 1)[0]);
  } catch {
    return null;
  }
  if (!relative || /[:\\\x00-\x1f\x7f]/.test(relative) || relative.startsWith("/")) return null;
  const file = posix.normalize(posix.join(posix.dirname(from), relative));
  if (file.split("/")[0] !== from.split("/")[0]) return null;
  return { map: parseMap(read(file)), from: file, external: true };
}

function coordinates(map, lineOffset, columnOffset, file, found) {
  if (!Array.isArray(map.sources) || !Array.isArray(map.sourcesContent) ||
      typeof map.mappings !== "string") return;
  const lines = map.sources.map((_, source) => relevantLines(map.sourcesContent[source]));
  if (!lines.some((hits) => hits.size)) return;
  let source = 0;
  let originalLine = 0;
  let originalColumn = 0;
  for (const [line, segments] of map.mappings.split(";").entries()) {
    let column = 0;
    for (const segment of segments.split(",")) {
      const fields = segmentValues(segment);
      if (!fields) continue;
      column += fields[0];
      if (fields.length === 1) continue;
      source += fields[1];
      originalLine += fields[2];
      originalColumn += fields[3];
      const name = map.sources[source];
      if (typeof name !== "string" || !name || column < 0 || originalColumn < 0) continue;
      const hits = lines[source]?.get(originalLine);
      if (!hits) continue;
      const origSource = sourceName(map.sourceRoot, name);
      const genLine = lineOffset + line + 1;
      const genCol = (line === 0 ? columnOffset : 0) + column + 1;
      for (const kind of hits) {
        const key = JSON.stringify([origSource, originalLine, kind]);
        const current = found.get(key);
        if (!current || genLine < current.gen_line || genLine === current.gen_line && genCol < current.gen_col) {
          found.set(key, { gen_file: file, gen_line: genLine, gen_col: genCol,
            orig_source: origSource, orig_line: originalLine + 1, kind });
        }
      }
    }
  }
}

export function mappedSecrets(file, text, read) {
  let reference;
  const annotations = /^[ \t]*\/\/[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\s]+)[ \t]*\r?$|\/\*[#@]\s*sourceMappingURL\s*=\s*([^\s*]+)\s*\*\//gm;
  for (const match of text.matchAll(annotations)) reference = match[1] ?? match[2];
  if (!reference) return [];
  const loaded = load(reference, file, read);
  if (!object(loaded?.map) || loaded.map.version !== 3) return [];
  const found = new Map();
  const sections = Array.isArray(loaded.map.sections) ? loaded.map.sections : null;
  if (sections) {
    for (const section of sections) {
      const offset = section?.offset;
      const lineOffset = Number.isInteger(offset?.line) && offset.line >= 0 ? offset.line : 0;
      const columnOffset = Number.isInteger(offset?.column) && offset.column >= 0 ? offset.column : 0;
      if (object(section.map) && section.map.version === 3) {
        coordinates(section.map, lineOffset, columnOffset, file, found);
      }
    }
  } else {
    coordinates(loaded.map, 0, 0, file, found);
  }
  return [...found.values()].sort((a, b) => a.gen_line - b.gen_line || a.gen_col - b.gen_col ||
    compare(a.kind, b.kind) || compare(a.orig_source, b.orig_source) || a.orig_line - b.orig_line);
}
