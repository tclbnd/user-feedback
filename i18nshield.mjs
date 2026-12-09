import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

/* ------------------------------------------------------------------ */
/* shared constants                                                     */
/* ------------------------------------------------------------------ */

const PROTO_BLOCKLIST = new Set([
  "__proto__",
  "constructor",
  "prototype",
  "toString",
  "valueOf",
  "__defineGetter__",
  "__defineSetter__",
  "__lookupGetter__",
  "__lookupSetter__",
]);

const LOCALE_RE = /^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$/;
const PARAM_RE = /^[A-Za-z][A-Za-z0-9_]{0,31}$/;
const ALLOWED_TYPES = new Set(["plural", "select", "selectordinal", "number", "date", "time"]);
const MAX_DEPTH = 4;
const MAX_PLACEHOLDERS = 16;

/* ================================================================== */
/* clean                                                                */
/* ================================================================== */

/* ---------------- HTML entity decoding ---------------- */

const NAMED_ENTITIES = {
  amp: "&",
  lt: "<",
  gt: ">",
  quot: '"',
  apos: "'",
  nbsp: " ",
  colon: ":",
  sol: "/",
  equals: "=",
  tab: "\t",
  newline: "\n",
};

function decodeEntitiesOneRound(input) {
  return input.replace(/&#(x?[0-9a-fA-F]+);?|&([a-zA-Z][a-zA-Z0-9]{0,15});?/g, (m, dec, named) => {
    if (dec !== undefined) {
      const code = dec[0] === "x" || dec[0] === "X"
        ? parseInt(dec.slice(1), 16)
        : parseInt(dec, 10);
      if (!Number.isFinite(code) || code <= 0) return m;
      try {
        return String.fromCodePoint(code);
      } catch {
        return m;
      }
    }
    if (named) {
      const key = named.toLowerCase();
      if (Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, key)) return NAMED_ENTITIES[key];
      return m;
    }
    return m;
  });
}

function decodeEntities(input, rounds = 3) {
  let prev = "";
  let cur = input;
  let n = 0;
  while (cur !== prev && n < rounds) {
    prev = cur;
    cur = decodeEntitiesOneRound(cur);
    n += 1;
  }
  return cur;
}

function stripControlChars(input) {
  return input.replace(/[\u0000-\u0020\u00a0\u1680\u2000-\u200f\u2028\u2029\u202f\u205f\u3000\ufeff]+/g, "");
}

/* ---------------- XSS sanitization ---------------- */

const COMMENT_RE = /<!--[\s\S]*?(?:-->|--!>)|<!\s*--[\s\S]*?--\s*>|<!--[\s\S]*$/g;
const PI_RE = /<\?[\s\S]*?\?>/g;
const TAG_RE = /<\/?[a-zA-Z][^<>]*>/g;
const ATTR_RE = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*(?:=\s*("[\s\S]*?"|'[\s\S]*?'|[^\s"'<>`]+))?/g;
const URI_ATTRS = new Set(["href", "src", "action", "xlink:href", "formaction"]);
const DANGEROUS_CONTAINERS = [
  "script",
  "style",
  "iframe",
  "object",
  "embed",
  "svg",
  "math",
  "noscript",
  "template",
  "textarea",
  "form",
];
const URI_BAD = ["javascript:", "vbscript:", "data:", "file:", "//"];

const CONTAINER_PATTERNS = DANGEROUS_CONTAINERS.map((tag) => ({
  tag,
  pairRe: new RegExp(`<${tag}(?:\\s[^<>]*)?>[\\s\\S]*?<\\/${tag}\\s*>`, "gi"),
  openRe: new RegExp(`<${tag}(?:\\s[^<>]*)?[\\s\\S]*$`, "i"),
  closeRe: new RegExp(`^[\\s\\S]*?<\\/${tag}\\s*>`, "i"),
}));

function isDangerousUri(rawValue) {
  const decoded = stripControlChars(decodeEntities(rawValue, 3)).toLowerCase();
  for (const bad of URI_BAD) {
    if (decoded.startsWith(bad)) return true;
  }
  return false;
}

function isDangerousStyle(rawValue) {
  let decoded = decodeEntities(rawValue, 3);
  decoded = decoded.replace(/\/\*[\s\S]*?\*\//g, "");
  decoded = stripControlChars(decoded).toLowerCase();
  return (
    decoded.includes("expression(") ||
    decoded.includes("url(javascript:") ||
    decoded.includes("-moz-binding")
  );
}

function isMaliciousTag(tagText) {
  if (tagText[1] === "/") return false;
  const isSelfClosing = tagText.endsWith("/>");
  const bodyEnd = isSelfClosing ? tagText.length - 2 : tagText.length - 1;
  const body = tagText.slice(1, bodyEnd);
  const nameMatch = /^([a-zA-Z][-a-zA-Z0-9_:]*)/.exec(body);
  if (!nameMatch) return false;
  ATTR_RE.lastIndex = nameMatch[0].length;
  let m;
  while ((m = ATTR_RE.exec(body)) !== null) {
    const attrName = m[1].toLowerCase();
    const rawValue = m[2] !== undefined ? m[2] : "";
    const value = rawValue.length >= 2 &&
      ((rawValue[0] === '"' && rawValue.endsWith('"')) ||
        (rawValue[0] === "'" && rawValue.endsWith("'")))
      ? rawValue.slice(1, -1)
      : rawValue;
    if (attrName.startsWith("on")) return true;
    if (URI_ATTRS.has(attrName) && value !== "" && isDangerousUri(value)) return true;
    if (attrName === "style" && isDangerousStyle(value)) return true;
  }
  return false;
}

function sanitizeXss(input, counters) {
  let out = input;

  out = out.replace(COMMENT_RE, () => {
    counters.blockedXss += 1;
    return "";
  });
  out = out.replace(PI_RE, () => {
    counters.blockedXss += 1;
    return "";
  });

  for (const { pairRe, openRe, closeRe } of CONTAINER_PATTERNS) {
    pairRe.lastIndex = 0;
    for (;;) {
      const next = out.replace(pairRe, () => {
        counters.blockedXss += 1;
        return "";
      });
      if (next === out) break;
      out = next;
    }
    for (;;) {
      let changed = false;
      let next = out.replace(openRe, () => {
        counters.blockedXss += 1;
        changed = true;
        return "";
      });
      next = next.replace(closeRe, () => {
        counters.blockedXss += 1;
        changed = true;
        return "";
      });
      if (!changed) break;
      out = next;
    }
  }

  out = out.replace(TAG_RE, (tagText) => {
    if (isMaliciousTag(tagText)) {
      counters.blockedXss += 1;
      return "";
    }
    return tagText;
  });

  return out;
}

/* ---------------- ICU MessageFormat validation ---------------- */

function validateIcu(msg) {
  const params = [];
  const seen = new Set();
  let depth = 0;
  let placeholders = 0;
  let i = 0;
  const n = msg.length;

  while (i < n) {
    const ch = msg[i];

    if (ch === "'") {
      if (msg[i + 1] === "'") {
        i += 2;
        continue;
      }
      const close = msg.indexOf("'", i + 1);
      if (close === -1) {
        return { valid: false, params };
      }
      i = close + 1;
      continue;
    }

    if (ch === "{") {
      depth += 1;
      if (depth > MAX_DEPTH) return { valid: false, params };
      placeholders += 1;
      if (placeholders > MAX_PLACEHOLDERS) return { valid: false, params };
      i += 1;
      if (i < n && msg[i] === "#") {
        continue;
      }
      let name = "";
      while (i < n && msg[i] !== "}" && msg[i] !== "," && msg[i] !== "{") {
        name += msg[i];
        i += 1;
      }
      name = name.trim();
      if (!PARAM_RE.test(name) || PROTO_BLOCKLIST.has(name)) return { valid: false, params };
      if (!seen.has(name)) {
        seen.add(name);
        params.push(name);
      }
      if (i < n && msg[i] === ",") {
        i += 1;
        let typeName = "";
        while (i < n && msg[i] !== "}" && msg[i] !== "," && msg[i] !== "{") {
          typeName += msg[i];
          i += 1;
        }
        typeName = typeName.trim();
        if (!ALLOWED_TYPES.has(typeName)) return { valid: false, params };
      }
      continue;
    }

    if (ch === "}") {
      if (depth === 0) return { valid: false, params };
      depth -= 1;
      i += 1;
      continue;
    }

    i += 1;
  }

  if (depth !== 0) return { valid: false, params };
  return { valid: true, params };
}

function escapeBraces(msg) {
  return msg.replace(/[{]/g, "&#123;").replace(/[}]/g, "&#125;");
}

/* ---------------- fallback graph cycles ---------------- */

function findCycles(graph) {
  const nodes = Object.keys(graph).sort();
  const cycles = [];
  const seenKeys = new Set();

  const dfs = (start, current, stack, onStack) => {
    const neighbors = (graph[current] ? [graph[current]] : []).slice().sort();
    for (const nb of neighbors) {
      if (nb === start) {
        const cyc = stack.slice();
        let minIdx = 0;
        for (let k = 1; k < cyc.length; k += 1) {
          if (cyc[k] < cyc[minIdx]) minIdx = k;
        }
        const rotated = cyc.slice(minIdx).concat(cyc.slice(0, minIdx));
        const closed = rotated.concat(rotated[0]);
        const key = closed.join("\u0000");
        if (!seenKeys.has(key)) {
          seenKeys.add(key);
          cycles.push(closed);
        }
      } else if (!onStack.has(nb) && nb > start && Object.prototype.hasOwnProperty.call(graph, nb)) {
        onStack.add(nb);
        stack.push(nb);
        dfs(start, nb, stack, onStack);
        stack.pop();
        onStack.delete(nb);
      }
    }
  };

  for (const start of nodes) {
    const onStack = new Set([start]);
    dfs(start, start, [start], onStack);
  }

  cycles.sort((a, b) => {
    const ka = a.join("\u0000");
    const kb = b.join("\u0000");
    return ka < kb ? -1 : ka > kb ? 1 : 0;
  });
  return cycles;
}

/* ---------------- main clean routine ---------------- */

function cleanBundle(raw) {
  const counters = { blockedProto: 0, blockedIcu: 0, blockedXss: 0 };
  const safeLocales = {};
  const locales = raw && typeof raw.locales === "object" && raw.locales !== null ? raw.locales : {};
  const baseLocale = typeof raw?.baseLocale === "string" ? raw.baseLocale : "en";

  for (const loc of Object.keys(locales)) {
    if (!LOCALE_RE.test(loc) || PROTO_BLOCKLIST.has(loc)) {
      counters.blockedProto += 1;
      continue;
    }
    const dict = locales[loc];
    if (!dict || typeof dict !== "object") continue;
    const cleanDict = {};
    for (const key of Object.keys(dict)) {
      const segments = key.split(".");
      let badKey = false;
      for (const seg of segments) {
        if (PROTO_BLOCKLIST.has(seg)) {
          badKey = true;
          break;
        }
      }
      if (badKey) {
        counters.blockedProto += 1;
        continue;
      }
      cleanDict[key] = dict[key];
    }
    safeLocales[loc] = cleanDict;
  }

  const icuCache = new Map();
  for (const loc of Object.keys(safeLocales)) {
    const dict = safeLocales[loc];
    for (const key of Object.keys(dict)) {
      let msg = dict[key];
      if (typeof msg !== "string") continue;

      msg = sanitizeXss(msg, counters);

      let result = icuCache.get(msg);
      if (result === undefined) {
        result = validateIcu(msg);
        icuCache.set(msg, result);
      }

      let invalid = !result.valid;
      if (!invalid && loc !== baseLocale) {
        const baseDict = safeLocales[baseLocale];
        const baseMsg = baseDict ? baseDict[key] : undefined;
        if (typeof baseMsg === "string") {
          let baseResult = icuCache.get(baseMsg);
          if (baseResult === undefined) {
            baseResult = validateIcu(baseMsg);
            icuCache.set(baseMsg, baseResult);
          }
          if (baseResult.valid) {
            const baseSet = new Set(baseResult.params);
            for (const p of result.params) {
              if (!baseSet.has(p)) {
                invalid = true;
                break;
              }
            }
          }
        }
      }

      if (invalid) {
        msg = escapeBraces(msg);
        counters.blockedIcu += 1;
      }
      dict[key] = msg;
    }
  }

  const rawFallbacks = raw && typeof raw.fallbacks === "object" && raw.fallbacks !== null
    ? raw.fallbacks
    : {};
  const graph = {};
  for (const k of Object.keys(rawFallbacks)) {
    const v = rawFallbacks[k];
    if (typeof v === "string") graph[k] = v;
  }
  const fallbackCycles = findCycles(graph);

  const missingKeys = {};
  const baseDict = safeLocales[baseLocale];
  if (baseDict) {
    const baseKeys = Object.keys(baseDict).sort();
    for (const loc of Object.keys(safeLocales).sort()) {
      if (loc === baseLocale) continue;
      const dict = safeLocales[loc];
      const have = new Set(Object.keys(dict));
      const miss = [];
      for (const k of baseKeys) {
        if (!have.has(k)) miss.push(k);
      }
      if (miss.length > 0) missingKeys[loc] = miss;
    }
  }

  return {
    ok: true,
    bundle: {
      baseLocale,
      locales: safeLocales,
      fallbacks: rawFallbacks,
    },
    blocked_proto: counters.blockedProto,
    blocked_icu: counters.blockedIcu,
    blocked_xss: counters.blockedXss,
    fallback_cycles: fallbackCycles,
    missing_keys: missingKeys,
  };
}

/* ================================================================== */
/* audit                                                                */
/* ================================================================== */

function listFilesRecursive(root, exts) {
  const out = [];
  const stack = [root];
  while (stack.length) {
    const dir = stack.pop();
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) {
      const full = path.join(dir, ent.name);
      if (ent.isDirectory()) {
        stack.push(full);
      } else if (ent.isFile() && exts.has(path.extname(ent.name).toLowerCase())) {
        out.push(full);
      }
    }
  }
  return out;
}

function toPosixRel(distDir, full) {
  return path.relative(distDir, full).split(path.sep).join("/");
}

function findImportCycles(chunks) {
  const graph = {};
  for (const k of Object.keys(chunks)) {
    const imp = chunks[k]?.imports;
    graph[k] = Array.isArray(imp) ? imp.filter((x) => typeof x === "string") : [];
  }
  const nodes = Object.keys(graph).sort();
  const cycles = [];
  const seenKeys = new Set();

  const dfs = (start, current, stack, onStack) => {
    const neighbors = graph[current].slice().sort();
    for (const nb of neighbors) {
      if (nb === start) {
        const cyc = stack.slice();
        let minIdx = 0;
        for (let k = 1; k < cyc.length; k += 1) {
          if (cyc[k] < cyc[minIdx]) minIdx = k;
        }
        const rotated = cyc.slice(minIdx).concat(cyc.slice(0, minIdx));
        const closed = rotated.concat(rotated[0]);
        const key = closed.join("\u0000");
        if (!seenKeys.has(key)) {
          seenKeys.add(key);
          cycles.push(closed);
        }
      } else if (!onStack.has(nb) && nb > start && Object.prototype.hasOwnProperty.call(graph, nb)) {
        onStack.add(nb);
        stack.push(nb);
        dfs(start, nb, stack, onStack);
        stack.pop();
        onStack.delete(nb);
      }
    }
  };

  for (const start of nodes) {
    const onStack = new Set([start]);
    dfs(start, start, [start], onStack);
  }

  cycles.sort((a, b) => {
    const ka = a.join("\u0000");
    const kb = b.join("\u0000");
    return ka < kb ? -1 : ka > kb ? 1 : 0;
  });
  return cycles;
}

/* ---------------- SourceMap VLQ ---------------- */

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_INDEX = new Int8Array(128).fill(-1);
for (let i = 0; i < B64.length; i += 1) B64_INDEX[B64.charCodeAt(i)] = i;

function decodeVlqMappings(mappingStr) {
  const lines = mappingStr.split(";");
  const entries = [];
  let genLine = 0;
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let nameIdx = 0;

  for (const line of lines) {
    let genCol = 0;
    if (line.length > 0) {
      const segs = line.split(",");
      for (const seg of segs) {
        if (seg.length === 0) continue;
        let p = 0;
        const decodeOne = () => {
          let result = 0;
          let shift = 0;
          let cont;
          do {
            const digit = B64_INDEX[seg.charCodeAt(p)];
            if (digit < 0) return null;
            p += 1;
            cont = digit & 32;
            result += (digit & 31) << shift;
            shift += 5;
          } while (cont);
          const neg = result & 1;
          result >>= 1;
          return neg ? -result : result;
        };
        const dGen = decodeOne();
        if (dGen === null) break;
        genCol += dGen;
        const entry = { genLine, genCol };
        if (p < seg.length) {
          const dSrc = decodeOne();
          const dOLine = decodeOne();
          const dOCol = decodeOne();
          if (dSrc === null || dOLine === null || dOCol === null) {
            entries.push(entry);
            continue;
          }
          srcIdx += dSrc;
          origLine += dOLine;
          origCol += dOCol;
          let dName = null;
          if (p < seg.length) dName = decodeOne();
          if (dName !== null) nameIdx += dName;
          entry.srcIdx = srcIdx;
          entry.origLine = origLine;
          entry.origCol = origCol;
          entry.nameIdx = dName === null ? -1 : nameIdx;
        }
        entries.push(entry);      }
    }
    genLine += 1;
  }
  return entries;
}

/* ---------------- secret detection in original sources ---------------- */

const SECRET_DEFS = [
  {
    kind: "aws_key",
    source: "\\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA)[A-Z0-9]{16}\\b",
    flags: "g",
  },
  {
    kind: "github_token",
    source: "\\bgh[pousr]_[A-Za-z0-9]{36,255}\\b",
    flags: "g",
  },
  {
    kind: "stripe_key",
    source: "\\b(?:sk|rk|pk)_(?:test|live)_[A-Za-z0-9]{16,99}\\b",
    flags: "g",
  },
  {
    kind: "private_key",
    source: "-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    flags: "g",
  },
];

function scanSecretsInSource(text) {
  const hits = [];
  const lines = text.split("\n");
  for (let li = 0; li < lines.length; li += 1) {
    const line = lines[li];
    for (const def of SECRET_DEFS) {
      const re = new RegExp(def.source, def.flags);
      let m;
      while ((m = re.exec(line)) !== null) {
        hits.push({ kind: def.kind, origLine: li, origCol: m.index, text: m[0] });
        if (m.index === re.lastIndex) re.lastIndex += 1;
      }
    }
  }
  return hits;
}

/* ---------------- sourcemap loading ---------------- */

const MAP_URL_RE = /\/\/[#@]\s*sourceMappingURL=([^\s"'*]+)\s*$/gm;

function parseSourceMap(text) {
  let obj;
  try {
    obj = JSON.parse(text);
  } catch {
    return null;
  }
  if (!obj || typeof obj !== "object") return null;
  return obj;
}

function resolveSource(mapDir, sourceRoot, source) {
  if (sourceRoot) {
    return path.resolve(mapDir, sourceRoot, source);
  }
  return path.resolve(mapDir, source);
}

function buildMapInfo(mapObj, mapDir) {
  if (Array.isArray(mapObj.sections)) {
    // Index map: each section carries an independent standard map whose
    // generated coordinates are offset onto the shared generated coordinate space.
    const sources = [];
    const sourcesContent = [];
    const sourceIndex = new Map();
    const entries = [];

    const internSource = (absPath, content) => {
      let idx = sourceIndex.get(absPath);
      if (idx === undefined) {
        idx = sources.length;
        sourceIndex.set(absPath, idx);
        sources.push(absPath);
        sourcesContent.push(content ?? null);
      } else if (sourcesContent[idx] === null && content !== null && content !== undefined) {
        sourcesContent[idx] = content;
      }
      return idx;
    };

    for (const section of mapObj.sections) {
      const nested = section.map;
      if (!nested || typeof nested !== "object") continue;
      const off = section.offset || {};
      const lineOffset = typeof off.line === "number" ? off.line : 0;
      const colOffset = typeof off.column === "number" ? off.column : 0;
      const nestedBase = buildMapInfo(nested, mapDir);

      const remap = nestedBase.sources.map((absPath, i) =>
        internSource(absPath, nestedBase.sourcesContent[i]));

      for (const e of nestedBase.entries) {
        const ne = {
          genLine: e.genLine + lineOffset,
          genCol: e.genCol + (e.genLine === 0 ? colOffset : 0),
        };
        if (e.srcIdx !== undefined && e.srcIdx >= 0 && e.srcIdx < remap.length) {
          ne.srcIdx = remap[e.srcIdx];
          ne.origLine = e.origLine;
          ne.origCol = e.origCol;
          ne.nameIdx = e.nameIdx;
        }
        entries.push(ne);
      }
    }
    return { sources, sourcesContent, entries };
  }

  const rawSources = Array.isArray(mapObj.sources) ? mapObj.sources : [];
  const rawContent = Array.isArray(mapObj.sourcesContent) ? mapObj.sourcesContent : [];
  const sources = rawSources.map((s) =>
    resolveSource(
      mapDir,
      typeof mapObj.sourceRoot === "string" ? mapObj.sourceRoot : "",
      s,
    ),
  );
  const entries = decodeVlqMappings(typeof mapObj.mappings === "string" ? mapObj.mappings : "");
  return { sources, sourcesContent: rawContent, entries };
}

function loadMapForJs(jsFile, jsText) {
  MAP_URL_RE.lastIndex = 0;
  let last = null;
  let m;
  while ((m = MAP_URL_RE.exec(jsText)) !== null) last = m[1];
  if (!last) return null;
  const mapDir = path.dirname(jsFile);

  if (last.startsWith("data:")) {
    const comma = last.indexOf(",");
    if (comma < 0) return null;
    const meta = last.slice(5, comma);
    const payload = last.slice(comma + 1);
    let text;
    if (/base64/i.test(meta)) {
      try {
        text = Buffer.from(payload, "base64").toString("utf8");
      } catch {
        return null;
      }
    } else {
      try {
        text = decodeURIComponent(payload);
      } catch {
        text = payload;
      }
    }
    const obj = parseSourceMap(text);
    if (!obj) return null;
    return buildMapInfo(obj, mapDir);
  }

  const clean = last.split("#")[0].split("?")[0];
  const mapPath = path.resolve(mapDir, clean);
  let text;
  try {
    text = fs.readFileSync(mapPath, "utf8");
  } catch {
    return null;
  }
  const obj = parseSourceMap(text);
  if (!obj) return null;
  return buildMapInfo(obj, path.dirname(mapPath));
}

/* ---------------- main audit routine ---------------- */

function auditDist(distDir) {
  const mp = path.join(distDir, "i18n-manifest.json");
  let manifest = {};
  if (fs.existsSync(mp)) {
    try {
      manifest = JSON.parse(fs.readFileSync(mp, "utf8"));
    } catch {
      manifest = {};
    }
  }
  const runtimeEntry = manifest.runtimeEntry || null;
  const catalogs = manifest.catalogs && typeof manifest.catalogs === "object" ? manifest.catalogs : {};
  const chunks = manifest.chunks && typeof manifest.chunks === "object" ? manifest.chunks : {};

  const referenced = new Set();
  if (runtimeEntry?.file) referenced.add(runtimeEntry.file);
  for (const v of Object.values(catalogs)) if (v?.file) referenced.add(v.file);
  for (const v of Object.values(chunks)) if (v?.file) referenced.add(v.file);

  const orphanAssets = [];
  const assetsDir = path.join(distDir, "assets");
  if (fs.existsSync(assetsDir)) {
    const files = listFilesRecursive(assetsDir, new Set([".js", ".mjs", ".json"]));
    for (const full of files) {
      const rel = toPosixRel(distDir, full);
      if (!referenced.has(rel)) orphanAssets.push(rel);
    }
  }
  orphanAssets.sort();

  const brokenRefs = [];
  const sriFailures = [];
  const sriSeen = new Set();

  const pushSri = (entry, file, reason) => {
    const key = `${entry}\u0000${reason}`;
    if (sriSeen.has(key)) return;
    sriSeen.add(key);
    sriFailures.push({ entry, file, reason });
  };

  const checkOne = (id, obj, opts = {}) => {
    if (!obj || typeof obj.file !== "string") return;
    const fp = path.join(distDir, obj.file);
    if (!fs.existsSync(fp)) {
      brokenRefs.push({ entry: id, ref: obj.file, reason: "missing_file" });
      return;
    }

    const integrity = obj.integrity;
    let validStrong = false;
    if (typeof integrity === "string") {
      const hm = /^(sha256|sha384|sha512)-([A-Za-z0-9+/=]+)$/.exec(integrity);
      if (hm) {
        let got;
        try {
          got = crypto.createHash(hm[1]).update(fs.readFileSync(fp)).digest("base64");
        } catch {
          got = null;
        }
        if (got !== null && got !== hm[2]) {
          pushSri(id, obj.file, "mismatch");
        }
        if (hm[1] === "sha384" || hm[1] === "sha512") validStrong = true;
      }
    }
    if (opts.requireStrong && !validStrong) {
      pushSri(id, obj.file, "weak_or_missing_sri");
    }
  };

  checkOne("runtimeEntry", runtimeEntry, { requireStrong: true });
  for (const [k, v] of Object.entries(catalogs)) {
    checkOne(`catalog:${k}`, v, { requireStrong: true });
  }
  for (const [k, v] of Object.entries(chunks)) {
    checkOne(k, v, { requireStrong: v?.isCritical === true });
  }

  for (const [k, v] of Object.entries(chunks)) {
    const imp = v?.imports;
    if (!Array.isArray(imp)) continue;
    for (const dep of imp) {
      if (typeof dep !== "string") continue;
      if (!Object.prototype.hasOwnProperty.call(chunks, dep)) {
        brokenRefs.push({ entry: k, ref: dep, reason: "missing_key" });
      }
    }
  }

  for (const [loc, v] of Object.entries(catalogs)) {
    if (!v || typeof v.file !== "string" || !Array.isArray(v.expectedKeys)) continue;
    const fp = path.join(distDir, v.file);
    if (!fs.existsSync(fp)) continue;
    let parsed;
    try {
      parsed = JSON.parse(fs.readFileSync(fp, "utf8"));
    } catch {
      continue;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) continue;
    for (const key of v.expectedKeys) {
      if (!Object.prototype.hasOwnProperty.call(parsed, key)) {
        brokenRefs.push({ entry: `catalog:${loc}`, ref: key, reason: "missing_translation" });
      }
    }
  }

  const brokenSeen = new Set();
  const brokenDedup = [];
  for (const r of brokenRefs) {
    const key = `${r.entry}\u0000${r.ref}\u0000${r.reason}`;
    if (brokenSeen.has(key)) continue;
    brokenSeen.add(key);
    brokenDedup.push(r);
  }
  brokenDedup.sort((a, b) => {
    const ka = `${a.entry}\u0000${a.ref}\u0000${a.reason}`;
    const kb = `${b.entry}\u0000${b.ref}\u0000${b.reason}`;
    return ka < kb ? -1 : ka > kb ? 1 : 0;
  });

  sriFailures.sort((a, b) => {
    const ka = `${a.entry}\u0000${a.reason}`;
    const kb = `${b.entry}\u0000${b.reason}`;
    return ka < kb ? -1 : ka > kb ? 1 : 0;
  });

  const importCycles = findImportCycles(chunks);

  const secretFindings = [];
  const jsFiles = listFilesRecursive(distDir, new Set([".js", ".mjs"])).sort();
  for (const jsFile of jsFiles) {
    let text;
    try {
      text = fs.readFileSync(jsFile, "utf8");
    } catch {
      continue;
    }
    const info = loadMapForJs(jsFile, text);
    if (!info) continue;

    const index = new Map();
    for (const e of info.entries) {
      if (e.srcIdx === undefined) continue;
      let bySrc = index.get(e.srcIdx);
      if (!bySrc) {
        bySrc = new Map();
        index.set(e.srcIdx, bySrc);
      }
      let arr = bySrc.get(e.origLine);
      if (!arr) {
        arr = [];
        bySrc.set(e.origLine, arr);
      }
      arr.push(e);
    }
    for (const bySrc of index.values()) {
      for (const pts of bySrc.values()) {
        pts.sort((a, b) => a.genCol - b.genCol || a.genLine - b.genLine);
      }
    }

    const genFile = toPosixRel(distDir, jsFile);
    for (let s = 0; s < info.sources.length; s += 1) {
      const origSourceAbs = info.sources[s];
      let sourceText = info.sourcesContent[s];
      if (typeof sourceText !== "string") {
        try {
          sourceText = fs.readFileSync(origSourceAbs, "utf8");
        } catch {
          continue;
        }
      }
      const hits = scanSecretsInSource(sourceText);
      if (hits.length === 0) continue;
      const bySrc = index.get(s);
      let origSource;
      const rel = path.relative(distDir, origSourceAbs).split(path.sep).join("/");
      origSource = rel.startsWith("..") ? origSourceAbs : rel;
      for (const hit of hits) {
        const pts = bySrc ? bySrc.get(hit.origLine) : undefined;
        if (!pts || pts.length === 0) continue;
        const point = pts[0];
        secretFindings.push({
          gen_file: genFile,
          gen_line: point.genLine + 1,
          gen_col: point.genCol,
          kind: hit.kind,
          orig_source: origSource,
          orig_line: hit.origLine + 1,
        });
      }
    }
  }

  const secretSeen = new Set();
  const secretDedup = [];
  for (const f of secretFindings) {
    const key = `${f.gen_file}\u0000${f.gen_line}\u0000${f.gen_col}\u0000${f.kind}`;
    if (secretSeen.has(key)) continue;
    secretSeen.add(key);
    secretDedup.push(f);
  }
  secretDedup.sort((a, b) => {
    const pairs = [
      [a.gen_file, b.gen_file],
      [String(a.gen_line), String(b.gen_line)],
      [String(a.gen_col), String(b.gen_col)],
      [a.kind, b.kind],
    ];
    for (const [x, y] of pairs) {
      if (x < y) return -1;
      if (x > y) return 1;
    }
    return 0;
  });

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenDedup,
    sri_failures: sriFailures,
    import_cycles: importCycles,
    secret_findings: secretDedup,
  };
}

/* ================================================================== */
/* bench                                                                */
/* ================================================================== */

function runBench() {
  const t0 = performance.now();
  const en = {};
  const zh = {};
  const fr = {};
  for (let i = 0; i < 400; i++) {
    en[`msg.${i}`] = `Hello {user}, you have {count, plural, one {# item} other {# items}} #${i}`;
    zh[`msg.${i}`] = i % 10 === 0
      ? `你好 {user} {injected} <script>x()</script><!-- c --!>`
      : `你好 {user}，共有 {count, plural, other {# 项}} #${i}`;
    fr[`msg.${i}`] = i % 15 === 0
      ? `Salut <svg><svg onload=alert(1)>leak</svg></svg> {user}`
      : `Bonjour {user}, {count} #${i}`;
  }
  const bundle = {
    baseLocale: "en",
    locales: { en, zh, fr },
    fallbacks: { zh: "en", fr: "en" },
  };
  for (let r = 0; r < 6; r++) cleanBundle(bundle);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "i18nshield-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(path.join(assets, "locales"), { recursive: true });
    const rt = Buffer.from("export const t=(k)=>k;\n");
    fs.writeFileSync(path.join(assets, "runtime.js"), rt);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const catalogs = {};
    for (const loc of ["en", "zh", "fr", "de", "ja"]) {
      const b = Buffer.from(JSON.stringify({ greeting: "hi", bye: "bye" }));
      const rel = `assets/locales/${loc}.json`;
      fs.writeFileSync(path.join(tmp, rel), b);
      catalogs[loc] = { file: rel, expectedKeys: ["greeting", "bye"], integrity: sri(b) };
    }
    const chunks = {};
    for (let i = 0; i < 40; i++) {
      const b = Buffer.from(`export const c${i}=${i};\n`);
      const rel = `assets/c${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      chunks[`c${i}`] = {
        file: rel,
        isCritical: i % 2 === 0,
        imports: i > 0 ? [`c${i - 1}`] : [],
        integrity: sri(b),
      };
    }
    fs.writeFileSync(
      path.join(tmp, "i18n-manifest.json"),
      JSON.stringify({
        runtimeEntry: { file: "assets/runtime.js", integrity: sri(rt) },
        baseLocale: "en",
        catalogs,
        chunks,
      }),
    );
    for (let k = 0; k < 5; k++) auditDist(tmp);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  const dt = (performance.now() - t0) / 1000;
  console.log(JSON.stringify({ ok: true, elapsed_sec: Number(dt.toFixed(4)) }));
}

const [, , cmd, arg] = process.argv;
if (cmd === "clean") {
  const data = JSON.parse(fs.readFileSync(arg, "utf8"));
  console.log(JSON.stringify(cleanBundle(data)));
} else if (cmd === "audit") {
  console.log(JSON.stringify(auditDist(arg)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node i18nshield.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
