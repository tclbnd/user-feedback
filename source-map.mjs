import { posix } from "node:path";

const base64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function fields(segment) {
  const out = [];
  let value = 0, shift = 0;
  for (const character of segment) {
    const digit = base64.indexOf(character);
    if (digit < 0) throw new Error("invalid mapping");
    value += (digit & 31) * 2 ** shift;
    if (digit & 32) shift += 5;
    else {
      out.push(value & 1 ? -(value >> 1) : value >> 1);
      shift = value = 0;
    }
  }
  if (shift) throw new Error("incomplete mapping");
  return out;
}

export function mapFor(text, file, read) {
  const url = /\/\/[#@]\s*sourceMappingURL=(\S+)/u.exec(text)?.[1];
  if (!url) return null;
  const local = posix.join(posix.dirname(file), url);
  const map = JSON.parse(read(local));
  if (!map) return null;
  if (map.version !== 3) throw new Error("unrecognized map");
  return map.mappings.split(";").map(line => {
    let generated = 0, source = 0, originalLine = 0, column = 0;
    return line.split(",").filter(Boolean).map(segment => {
      const [delta, s, l, c] = fields(segment);
      generated += delta;
      if (s === undefined) return { generated, original: null };
      source += s;
      originalLine += l;
      column += c;
      return { generated, original: { source: map.sources[source] && posix.join(posix.dirname(file), map.sources[source]), line: originalLine, column } };
    });
  });
}

export function originalAt(map, line, column) {
  let found = null;
  for (const segment of map?.[line] ?? []) {
    if (segment.generated > column) break;
    found = segment.original;
  }
  return found;
}
