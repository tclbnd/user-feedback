import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";

const MAX_DEPTH = 64;

const ALLOWED_TAGS = new Map([
  ["svg", "svg"], ["g", "g"], ["defs", "defs"], ["symbol", "symbol"],
  ["use", "use"], ["path", "path"], ["circle", "circle"], ["ellipse", "ellipse"],
  ["rect", "rect"], ["line", "line"], ["polyline", "polyline"],
  ["polygon", "polygon"], ["text", "text"], ["tspan", "tspan"],
  ["lineargradient", "linearGradient"], ["radialgradient", "radialGradient"],
  ["stop", "stop"], ["clippath", "clipPath"], ["mask", "mask"],
]);

const DROP_TAGS = new Set([
  "script", "style", "foreignobject", "desc", "title", "iframe", "object",
  "embed", "form", "input", "audio", "video", "image", "animate",
  "animatemotion", "animatetransform", "set", "handler", "listener", "a",
  "math", "template", "noscript", "textarea", "xmp", "meta", "link", "base",
]);

const GLOBAL_ATTRS = new Set([
  "id", "class", "fill", "stroke", "stroke-width", "stroke-linecap",
  "stroke-linejoin", "opacity", "fill-opacity", "stroke-opacity", "transform",
  "style", "clip-path", "mask",
]);

const GEOMETRY_ATTRS = new Set([
  "d", "cx", "cy", "r", "rx", "ry", "x", "y", "width", "height",
  "x1", "y1", "x2", "y2", "points", "dx", "dy", "text-anchor", "fx", "fy",
  "gradientunits", "offset", "stop-color", "stop-opacity",
]);

const TAG_ONLY_ATTRS = new Map([
  ["svg", new Set(["viewbox", "width", "height", "xmlns"])],
  ["symbol", new Set(["viewbox", "width", "height"])],
  ["use", new Set(["href", "xlink:href", "x", "y", "width", "height"])],
]);

const ATTR_CANON = new Map([
  ["id", "id"], ["class", "class"], ["fill", "fill"], ["stroke", "stroke"],
  ["stroke-width", "stroke-width"], ["stroke-linecap", "stroke-linecap"],
  ["stroke-linejoin", "stroke-linejoin"], ["opacity", "opacity"],
  ["fill-opacity", "fill-opacity"], ["stroke-opacity", "stroke-opacity"],
  ["transform", "transform"], ["style", "style"], ["clip-path", "clip-path"],
  ["mask", "mask"], ["viewbox", "viewBox"], ["width", "width"],
  ["height", "height"], ["xmlns", "xmlns"], ["href", "href"],
  ["xlink:href", "href"], ["x", "x"], ["y", "y"], ["d", "d"], ["cx", "cx"],
  ["cy", "cy"], ["r", "r"], ["rx", "rx"], ["ry", "ry"], ["x1", "x1"],
  ["y1", "y1"], ["x2", "x2"], ["y2", "y2"], ["points", "points"],
  ["dx", "dx"], ["dy", "dy"], ["text-anchor", "text-anchor"], ["fx", "fx"],
  ["fy", "fy"], ["gradientunits", "gradientUnits"], ["offset", "offset"],
  ["stop-color", "stop-color"], ["stop-opacity", "stop-opacity"],
]);

const SENSITIVE_IDS = new Set([
  "window", "document", "location", "body", "forms", "scripts", "cookie",
  "domain", "parent", "top", "self", "defaultview", "createelement",
  "getelementbyid", "__proto__", "prototype", "constructor",
]);

const SAFE_ID_RE = /^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$/;
const NUMERIC_RE = /^[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[a-z%]{0,6})?$/i;
const COLOR_NEUTRAL_RE = /^[0-9a-zA-Z#%.,\s+\-/()]*$/;
const COLOR_FUNC_RE = /(?:^|[\s(,])([a-zA-Z]+)\s*\(/g;
const SAFE_COLOR_FUNCS = new Set(["rgb", "rgba", "hsl", "hsla"]);

const STYLE_PROPS = new Set([
  "fill", "stroke", "stroke-width", "opacity", "fill-opacity",
  "stroke-opacity", "font-size", "font-weight", "font-family", "text-anchor",
  "display", "visibility",
]);

const CSS_FORBIDDEN_RE = /javascript|vbscript|expression|@import|behavior|-moz-binding|data:/i;

const NAMED_ENTITIES = new Map([
  ["amp", "&"], ["lt", "<"], ["gt", ">"], ["quot", "\x22"], ["apos", "\x27"],
  ["nbsp", " "], ["colon", ":"], ["sol", "/"], ["bsol", "\x5c"],
  ["lpar", "("], ["rpar", ")"], ["tab", "\t"], ["newline", "\n"],
]);
// @@END1@@

function isWsCode(c) {
  return c === 32 || c === 9 || c === 10 || c === 12 || c === 13;
}

function isTagNameCode(c) {
  return (c >= 97 && c <= 122) || (c >= 65 && c <= 90) ||
    (c >= 48 && c <= 57) || c === 45 || c === 95 || c === 58;
}

function isControlCode(c) {
  return (c < 32 && c !== 9 && c !== 10 && c !== 13) || (c >= 127 && c <= 159);
}

function stripControlChars(s) {
  if (!s) return s;
  let needs = false;
  for (let i = 0; i < s.length; i++) if (isControlCode(s.charCodeAt(i))) { needs = true; break; }
  if (!needs) return s;
  let out = "";
  let last = 0;
  for (let i = 0; i < s.length; i++) {
    if (isControlCode(s.charCodeAt(i))) {
      if (i > last) out += s.slice(last, i);
      last = i + 1;
    }
  }
  if (last < s.length) out += s.slice(last);
  return out;
}

function safeCodePoint(cp) {
  if (!Number.isFinite(cp) || cp <= 0 || cp > 0x10ffff) return "";
  if (cp >= 0xd800 && cp <= 0xdfff) return "";
  if (isControlCode(cp)) return "";
  return String.fromCodePoint(cp);
}

function decodeEntities(s) {
  if (s.indexOf("&") === -1) return s;
  return s.replace(/&(?:#(\d{1,8})|#x([0-9a-fA-F]{1,8})|([a-zA-Z][a-zA-Z0-9]{1,31}))(;?)/g,
    (m, dec, hex, name) => {
      if (dec !== undefined) return safeCodePoint(Number(dec));
      if (hex !== undefined) return safeCodePoint(parseInt(hex, 16));
      const named = NAMED_ENTITIES.get(name) || NAMED_ENTITIES.get(name.toLowerCase());
      return named === undefined ? m : named;
    });
}

function decodeValue(raw) {
  return stripControlChars(decodeEntities(String(raw)));
}

function escapeAttr(v) {
  if (v.indexOf("&") === -1 && v.indexOf("<") === -1 && v.indexOf(">") === -1 &&
      v.indexOf("\x22") === -1) return v;
  return v.replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/\x22/g, "&quot;");
}

function escapeText(v) {
  if (v.indexOf("&") === -1 && v.indexOf("<") === -1 && v.indexOf(">") === -1) return v;
  return v.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function isValidId(id) {
  return SAFE_ID_RE.test(id) && !SENSITIVE_IDS.has(id.toLowerCase());
}

function stripCssNoise(value) {
  let v = value;
  v = v.replace(/\\([0-9a-fA-F]{1,6})(?:\s)?/g, (m, hex) => safeCodePoint(parseInt(hex, 16)));
  v = v.replace(/\\([\s\S])/g, "$1");
  let prev;
  do {
    prev = v;
    v = v.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\*[\s\S]*$/g, "");
  } while (v !== prev);
  return stripControlChars(v);
}

function safeLocalUrlToken(token) {
  let inner = token.trim();
  if (inner.length >= 2) {
    const f = inner.charCodeAt(0);
    const l = inner.charCodeAt(inner.length - 1);
    if ((f === 34 && l === 34) || (f === 39 && l === 39)) inner = inner.slice(1, -1).trim();
  }
  if (!inner.startsWith("#")) return false;
  return isValidId(decodeValue(inner.slice(1)).trim());
}

function sanitizePaint(raw) {
  let v = stripCssNoise(decodeValue(String(raw))).trim();
  if (!v) return null;
  const low = v.toLowerCase();
  if (low === "none" || low === "transparent" || low === "inherit") return low;
  if (low === "currentcolor") return "currentColor";
  if (CSS_FORBIDDEN_RE.test(v)) return null;
  if (/[\\;{}<>]/.test(v)) return null;

  const urlRe = /url\s*\(\s*([^)]*?)\s*\)/gi;
  let badUrl = false;
  let cleaned = v.replace(urlRe, (m, inner) => {
    if (!safeLocalUrlToken(inner)) { badUrl = true; return ""; }
    return " ";
  });
  if (badUrl) return null;
  if (/\burl\b/i.test(cleaned)) return null;
  cleaned = cleaned.replace(/  +/g, " ");
  if (/[()]/.test(cleaned)) {
    if (!COLOR_NEUTRAL_RE.test(cleaned)) return null;
    COLOR_FUNC_RE.lastIndex = 0;
    const fn = [];
    let fm;
    while ((fm = COLOR_FUNC_RE.exec(cleaned)) !== null) fn.push(fm[1].toLowerCase());
    if (fn.length === 0) return null;
    for (const f of fn) if (!SAFE_COLOR_FUNCS.has(f)) return null;
    let depth = 0;
    for (const ch of cleaned) {
      if (ch === "(") depth++;
      else if (ch === ")") { depth--; if (depth < 0) return null; }
    }
    if (depth !== 0) return null;
  } else if (!COLOR_NEUTRAL_RE.test(cleaned)) {
    return null;
  }
  return v.trim();
}

function sanitizeStyle(raw) {
  const decoded = stripCssNoise(decodeValue(String(raw)));
  if (CSS_FORBIDDEN_RE.test(decoded)) return null;
  const urlRe = /url\s*\(\s*([^)]*?)\s*\)/gi;
  let um;
  while ((um = urlRe.exec(decoded)) !== null) {
    if (!safeLocalUrlToken(um[1])) return null;
  }
  const decls = [];
  for (const piece of decoded.split(";")) {
    const txt = piece.trim();
    if (!txt) continue;
    const idx = txt.indexOf(":");
    if (idx < 0) continue;
    const prop = txt.slice(0, idx).trim().toLowerCase();
    if (!STYLE_PROPS.has(prop)) continue;
    let val = txt.slice(idx + 1).trim();
    if (!val || CSS_FORBIDDEN_RE.test(val)) continue;
    let ok = false;
    if (prop === "fill" || prop === "stroke") {
      const p = sanitizePaint(val);
      if (p !== null) { val = p; ok = true; }
    } else if (prop === "font-family") {
      ok = /^[A-Za-z0-9 _,.'"\-@]{1,200}$/.test(val) && !/[\\;{}()]/.test(val);
    } else if (prop === "font-weight") {
      ok = NUMERIC_RE.test(val) || /^(?:normal|bold|bolder|lighter)$/i.test(val);
    } else if (prop === "text-anchor") {
      ok = /^(?:start|middle|end)$/i.test(val);
    } else if (prop === "display") {
      ok = /^(?:none|inline|block|inline-block|inherit)$/i.test(val);
    } else if (prop === "visibility") {
      ok = /^(?:visible|hidden|collapse|inherit)$/i.test(val);
    } else {
      ok = NUMERIC_RE.test(val);
    }
    if (ok) decls.push(prop + ": " + val);
  }
  return decls.length ? decls.join("; ") : null;
}

function hasExplicitClose(rawAttrs) {
  for (let a = 0; a < rawAttrs.length; a++) {
    const nm = String(rawAttrs[a][0]).toLowerCase();
    if (nm.startsWith("/")) return true;
  }
  return false;
}function buildAttrs(tagLower, rawAttrs) {
  if (rawAttrs.length === 0) return { text: "", dropped: 0 };
  let dropped = 0;
  const seen = new Set();
  const parts = [];
  for (let a = 0; a < rawAttrs.length; a++) {
    const keyLower = String(rawAttrs[a][0]).toLowerCase();
    if (seen.has(keyLower) || ((keyLower === "href" || keyLower === "xlink:href") &&
        (seen.has("href") || seen.has("xlink:href")))) { dropped++; continue; }
    seen.add(keyLower);
    const pair = sanitizeAttribute(tagLower, rawAttrs[a][0], rawAttrs[a][1]);
    if (!pair) { dropped++; continue; }
    parts.push(pair[0] + "=\x22" + escapeAttr(pair[1]) + "\x22");
  }
  return { text: parts.length ? " " + parts.join(" ") : "", dropped };
}

function normalizeViewBox(raw) {
  const v = decodeValue(raw).trim();
  const parts = v.split(/[\s,]+/);
  if (parts.length !== 4) return null;
  for (const p of parts) if (!NUMERIC_RE.test(p)) return null;
  return v;
}

function sanitizeAttribute(tagLower, rawName, rawValue) {
  const keyLower = String(rawName).toLowerCase();
  if (keyLower.startsWith("on")) return null;
  const canonical = ATTR_CANON.get(keyLower);
  if (!canonical) return null;
  const tagOnly = TAG_ONLY_ATTRS.get(tagLower);
  const allowed = GLOBAL_ATTRS.has(keyLower) || GEOMETRY_ATTRS.has(keyLower) ||
    (tagOnly ? tagOnly.has(keyLower) : false);
  if (!allowed) return null;
  if ((keyLower === "href" || keyLower === "xlink:href") && tagLower !== "use") return null;

  const value = decodeValue(rawValue === undefined ? "" : rawValue);
  switch (keyLower) {
    case "id": {
      const id = value.trim();
      return isValidId(id) ? [canonical, id] : null;
    }
    case "href":
    case "xlink:href": {
      const v = value.trim();
      if (!v.startsWith("#")) return null;
      const id = v.slice(1).trim();
      return isValidId(id) ? [canonical, "#" + id] : null;
    }
    case "fill":
    case "stroke":
    case "clip-path":
    case "mask": {
      const p = sanitizePaint(value);
      return p === null ? null : [canonical, p];
    }
    case "style": {
      const st = sanitizeStyle(value);
      return st === null ? null : [canonical, st];
    }
    case "xmlns":
      return value.trim() === "http://www.w3.org/2000/svg" ? [canonical, value.trim()] : null;
    case "viewbox": {
      const vb = normalizeViewBox(value);
      return vb === null ? null : [canonical, vb];
    }
    case "transform": {
      const v = value.trim();
      if (!v || /[\\;{}<>]/.test(v) || CSS_FORBIDDEN_RE.test(v)) return null;
      if (!/^[A-Za-z0-9\s.,%()+\-*/]*$/.test(v)) return null;
      return [canonical, v];
    }
    case "class": {
      const v = value.trim();
      return /[<>"']/.test(v) ? null : [canonical, v];
    }
    case "d": {
      const v = value.trim();
      if (!/^[A-Za-z0-9\s.,+\-]*$/.test(v)) return null;
      return [canonical, v];
    }
    case "points": {
      const v = value.trim();
      return /^[0-9eE.,+\-\s]*$/.test(v) ? [canonical, v] : null;
    }
    case "text-anchor": {
      const v = value.trim();
      return /^(?:start|middle|end)$/i.test(v) ? [canonical, v] : null;
    }
    case "gradientunits": {
      const v = value.trim();
      return /^(?:userSpaceOnUse|objectBoundingBox)$/i.test(v) ? [canonical, v] : null;
    }
    case "stop-color": {
      const p = sanitizePaint(value);
      return p === null ? null : [canonical, p];
    }
    case "stroke-linecap": {
      const v = value.trim();
      return /^(?:butt|round|square)$/i.test(v) ? [canonical, v] : null;
    }
    case "stroke-linejoin": {
      const v = value.trim();
      return /^(?:miter|round|bevel|miter-clip|arcs)$/i.test(v) ? [canonical, v] : null;
    }
    case "width":
    case "height":
    case "offset": {
      const v = value.trim();
      return NUMERIC_RE.test(v) ? [canonical, v] : null;
    }
    default: {
      const v = value.trim();
      return NUMERIC_RE.test(v) ? [canonical, v] : null;
    }
  }
}
// @@END2@@

export function sanitizeSvg(input) {
  const src = String(input);
  const n = src.length;
  let droppedTags = 0;
  let droppedAttrs = 0;

  const chunks = [];
  const stack = [];
  const openByName = new Map();
  let dropDepth = 0;
  let depth = 0;
  let i = 0;

  const pushOpen = (frame) => {
    stack.push(frame);
    frame.open = true;
    if (frame.dropper) dropDepth++;
    else depth++;
    const arr = openByName.get(frame.lower);
    if (arr) arr.push(frame); else openByName.set(frame.lower, [frame]);
  };

  const popFrame = (frame) => {
    if (frame.dropper) { if (dropDepth > 0) dropDepth--; }
    else if (depth > 0) depth--;
    frame.open = false;
  };

  const flushText = (raw) => {
    if (dropDepth > 0) return;
    const text = decodeValue(raw);
    if (text) chunks.push(escapeText(text));
  };

  const closeTag = (lower) => {
    const arr = openByName.get(lower);
    if (!arr) return false;
    while (arr.length && !arr[arr.length - 1].open) arr.pop();
    if (!arr.length) { openByName.delete(lower); return false; }
    const frame = arr[arr.length - 1];
    const targetIndex = stack.lastIndexOf(frame);
    if (targetIndex < 0) { arr.pop(); return false; }
    arr.pop();
    if (!arr.length) openByName.delete(lower);
    while (stack.length > targetIndex) {
      const f = stack.pop();
      if (f.rendered) chunks.push("</" + f.name + ">");
      popFrame(f);
    }
    return true;
  };

  while (i < n) {
    const lt = src.indexOf("<", i);
    if (lt < 0) { flushText(src.slice(i)); break; }
    if (lt > i) flushText(src.slice(i, lt));
    i = lt;
    const c1 = src.charCodeAt(i + 1);

    if (c1 === 33) { // '!' comment / CDATA / declaration
      if (src.startsWith("<!--", i)) {
        const endA = src.indexOf("-->", i + 4);
        const endB = src.indexOf("--!>", i + 4);
        let end = -1;
        let termLen = 3;
        if (endA >= 0 && (endB < 0 || endA <= endB)) { end = endA; termLen = 3; }
        else if (endB >= 0) { end = endB; termLen = 4; }
        i = end >= 0 ? end + termLen : n;
        continue;
      }
      if (src.startsWith("<![CDATA[", i)) {
        const end = src.indexOf("]]>", i + 9);
        i = end >= 0 ? end + 3 : n;
        continue;
      }
      let j = i + 2;
      let quote = 0;
      while (j < n) {
        const c = src.charCodeAt(j);
        if (quote) { if (c === quote) quote = 0; j++; continue; }
        if (c === 34 || c === 39) { quote = c; j++; continue; }
        if (c === 62) { j++; break; }
        j++;
      }
      i = j;
      continue;
    }

    if (c1 === 63) { // '?' processing instruction
      const end = src.indexOf("?>", i + 2);
      i = end >= 0 ? end + 2 : n;
      continue;
    }

    let j = i + 1;
    let closing = false;
    if (src.charCodeAt(j) === 47) { closing = true; j++; }
    const nameStart = j;
    while (j < n && isTagNameCode(src.charCodeAt(j))) j++;
    const name = src.slice(nameStart, j);
    if (!name) { flushText("<"); i++; continue; }

    const rawAttrs = [];
    let selfClose = false;
    let k = j;
    while (k < n) {
      while (k < n && isWsCode(src.charCodeAt(k))) k++;
      if (k >= n) break;
      const c = src.charCodeAt(k);
      if (c === 62) { k++; break; }
      if (c === 47) {
        let k2 = k + 1;
        while (k2 < n && isWsCode(src.charCodeAt(k2))) k2++;
        if (k2 < n && src.charCodeAt(k2) === 62) { selfClose = true; k = k2 + 1; break; }
        k++;
        continue;
      }
      if (c === 34 || c === 39) { k++; continue; }
      const an = k;
      while (k < n) {
        const cc = src.charCodeAt(k);
        if (isWsCode(cc) || cc === 61 || cc === 62 || cc === 47) break;
        k++;
      }
      if (k === an) { k++; continue; }
      const rawName = src.slice(an, k);
      let w = k;
      while (w < n && isWsCode(src.charCodeAt(w))) w++;
      if (w < n && src.charCodeAt(w) === 61) {
        w++;
        while (w < n && isWsCode(src.charCodeAt(w))) w++;
        if (w >= n) { k = n; break; }
        const q = src.charCodeAt(w);
        if (q === 34 || q === 39) {
          const endq = src.indexOf(String.fromCharCode(q), w + 1);
          if (endq >= 0) {
            rawAttrs.push([rawName, src.slice(w + 1, endq)]);
            k = endq + 1;
          } else {
            rawAttrs.push([rawName, src.slice(w + 1)]);
            k = n;
          }
        } else {
          const vn = w;
          while (w < n) {
            const cc = src.charCodeAt(w);
            if (isWsCode(cc) || cc === 62 || cc === 47) break;
            w++;
          }
          rawAttrs.push([rawName, src.slice(vn, w)]);
          k = w;
        }
      } else {
        rawAttrs.push([rawName, ""]);
        k = w;
      }
    }
    i = k;

    const lower = name.toLowerCase();
    if (closing) {
      if (!closeTag(lower) && !ALLOWED_TAGS.has(lower)) droppedTags++;
      continue;
    }

    if (DROP_TAGS.has(lower)) {
      droppedTags++;
      if (!selfClose) {
        if (hasExplicitClose(rawAttrs)) continue;
        pushOpen({ lower, name, prev: null, dropper: true, rendered: false });
      }
      continue;
    }

    const keptName = ALLOWED_TAGS.get(lower);
    if (!keptName) {
      droppedTags++;
      if (!selfClose) pushOpen({ lower, name, prev: null, dropper: false, rendered: false });
      continue;
    }

    if (dropDepth > 0) {
      if (!selfClose) pushOpen({ lower, name, prev: null, dropper: false, rendered: false });
      continue;
    }

    const attrs = buildAttrs(lower, rawAttrs);
    droppedAttrs += attrs.dropped;
    if (selfClose) {
      chunks.push("<" + keptName + attrs.text + "/>");
      continue;
    }
    if (depth < MAX_DEPTH) {
      chunks.push("<" + keptName + attrs.text + ">");
      pushOpen({ lower, name: keptName, prev: null, dropper: false, rendered: true });
    } else {
      // Deeper than the cap: flatten this element but keep its content.
      pushOpen({ lower, name: keptName, prev: null, dropper: false, rendered: false });
    }
  }

  while (stack.length) {
    const f = stack.pop();
    if (f.rendered) chunks.push("</" + f.name + ">");
    popFrame(f);
  }

  return { ok: true, svg: chunks.join(""), dropped_tags: droppedTags, dropped_attrs: droppedAttrs };
}

// @@END3@@

const BASE64_MAP = new Int8Array(128).fill(-1);
const BASE64_TABLE = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
(function initB64() {
  const chars = BASE64_TABLE;
  for (let i = 0; i < chars.length; i++) BASE64_MAP[chars.charCodeAt(i)] = i;
})();

function parseSegments(map) {
  const flat = [];
  const mappings = map && typeof map.mappings === "string" ? map.mappings : "";
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let line = 0;
  let genCol = 0;
  let i = 0;
  const n = mappings.length;
  while (i <= n) {
    const c = i < n ? mappings.charCodeAt(i) : 59;
    if (c === 59 /* ';' */) {
      line++;
      genCol = 0;
      i++;
      continue;
    }
    if (c === 44 /* ',' */) { i++; continue; }
    // Decode one VLQ group in place.
    const vals = [];
    while (i < n) {
      const cc = mappings.charCodeAt(i);
      if (cc === 44 || cc === 59) break;
      let digit = cc < 128 ? BASE64_MAP[cc] : -1;
      if (digit < 0) { i++; continue; }
      i++;
      let more = digit & 32;
      const negate = digit & 1;
      let value = (digit & 31) >>> 1;
      let shift = 4;
      while (more && i < n) {
        const d2 = mappings.charCodeAt(i);
        let dg = d2 < 128 ? BASE64_MAP[d2] : -1;
        i++;
        if (dg < 0) continue;
        more = dg & 32;
        value += (dg & 31) << shift;
        shift += 5;
      }
      vals.push(negate ? -(value >>> 0) : (value >>> 0));
    }
    if (!vals.length) { if (i < n) i++; continue; }
    genCol += vals[0];
    if (vals.length >= 4) {
      srcIdx += vals[1];
      origLine += vals[2];
      origCol += vals[3];
      flat.push(line, genCol, srcIdx, origLine, origCol);
    }
    if (i < n && mappings.charCodeAt(i) === 44) i++;
    if (i >= n && c !== 59) break;
  }
  return flat;
}

function lookupByOriginal(flat, sourceIndex, origLine, origCol) {
  let bestOrig = -1;
  let bestGenLine = 0;
  let bestGenCol = 0;
  let found = false;
  for (let i = 0; i < flat.length; i += 5) {
    if (flat[i + 2] !== sourceIndex || flat[i + 3] !== origLine) continue;
    const oc = flat[i + 4];
    if (oc <= origCol && (!found || oc > bestOrig ||
        (oc === bestOrig && flat[i + 1] < bestGenCol))) {
      bestOrig = oc;
      bestGenLine = flat[i];
      bestGenCol = flat[i + 1];
      found = true;
    }
  }
  if (!found) return { genLine: 0, genCol: 0 };
  return { genLine: bestGenLine, genCol: bestGenCol };
}

function lookupByGenerated(flat, genLine, genCol) {
  let bestGen = -1;
  let bestIdx = -1;
  for (let i = 0; i < flat.length; i += 5) {
    if (flat[i] !== genLine) continue;
    const gc = flat[i + 1];
    if (gc <= genCol && gc > bestGen) { bestGen = gc; bestIdx = i; }
  }
  if (bestIdx < 0) return null;
  return { srcIdx: flat[bestIdx + 2], origLine: flat[bestIdx + 3], origCol: flat[bestIdx + 4] };
}

const SECRET_RES = [
  /AKIA[0-9A-Z]{16}/,
  /sk_live_[A-Za-z0-9]{12,}/,
  /BEGIN PRIVATE KEY/,
  /API_SECRET\s*=\s*["'][^"']{6,}["']/,
];

function lineColAt(content, index) {
  let line = 0;
  let lineStart = 0;
  for (let i = 0; i < index; i++) {
    if (content.charCodeAt(i) === 10) { line++; lineStart = i + 1; }
  }
  return { line, col: index - lineStart };
}

function mapObjectFromText(text) {
  if (!text) return null;
  try { return JSON.parse(text); } catch { return null; }
}

function decodeDataUri(uri) {
  const comma = uri.indexOf(",");
  if (comma < 0) return null;
  const meta = uri.slice(5, comma);
  const payload = uri.slice(comma + 1);
  try {
    if (meta.indexOf(";base64") !== -1) return Buffer.from(payload, "base64").toString("utf8");
    return decodeURIComponent(payload);
  } catch { return null; }
}

function stripRefQuery(ref) {
  let r = ref;
  const q = r.indexOf("?");
  if (q >= 0) r = r.slice(0, q);
  const h = r.indexOf("#");
  if (h >= 0) r = r.slice(0, h);
  try { return decodeURIComponent(r); } catch { return r; }
}

function resolveLocalRef(root, baseDir, ref) {
  const clean = stripRefQuery(String(ref).trim());
  if (!clean || /^[a-z][a-z0-9+.-]*:/i.test(clean) || clean.startsWith("//")) return null;
  const rel = clean.replace(/^\.?\//, "");
  const candidates = [path.resolve(baseDir, rel), path.resolve(root, rel)];
  for (const c of candidates) {
    try { if (fs.statSync(c).isFile()) return c; } catch { /* ignore */ }
  }
  return candidates[0];
}

function loadMapAt(mapPath) {
  if (!mapPath) return null;
  if (mapPath.startsWith("data:")) return mapObjectFromText(decodeDataUri(mapPath));
  try { return mapObjectFromText(fs.readFileSync(mapPath, "utf8")); } catch { return null; }
}

function flattenIndexMap(obj) {
  const out = [];
  const walk = (map, lineOff, colOff, depth) => {
    if (!map || typeof map !== "object" || depth > 16) return;
    if (Array.isArray(map.sections)) {
      for (const sec of map.sections) {
        if (!sec || typeof sec !== "object") continue;
        const off = sec.offset || {};
        const sl = Number(off.line) || 0;
        const sc = Number(off.column) || 0;
        walk(sec.map, lineOff + sl, colOff + sc, depth + 1);
      }
      return;
    }
    out.push({ map, lineOffset: lineOff, colOffset: colOff });
  };
  walk(obj, 0, 0, 0);
  return out;
}

function normalizeUpstreamEntries(mapObj) {
  const raw = mapObj && (mapObj.x_upstreamMaps !== undefined ? mapObj.x_upstreamMaps : mapObj.x_upstream);
  if (!raw) return [];
  const entries = [];
  const add = (value, key) => {
    if (typeof value === "string") entries.push({ path: value, source: null });
    else if (value && typeof value === "object") {
      entries.push({
        path: value.sourceMapPath || value.mapPath || value.path || value.map || value.src || value.url || value.file || null,
        source: value.source || value.generatedSource || value.sourceFile || value.originalSource || value.generated || key || null,
      });
    }
  };
  if (Array.isArray(raw)) { for (const e of raw) add(e, null); }
  else if (typeof raw === "object") {
    if (typeof raw.path === "string" || typeof raw.sourceMapPath === "string") add(raw, null);
    else for (const key of Object.keys(raw)) add(raw[key], key);
  } else if (typeof raw === "string") add(raw, null);
  return entries.filter((e) => e.path);
}

function matchSource(a, b) {
  if (!a || !b) return false;
  const na = String(a).replace(/\\/g, "/");
  const nb = String(b).replace(/\\/g, "/");
  if (na === nb) return true;
  const ba = na.slice(na.lastIndexOf("/") + 1);
  const bb = nb.slice(nb.lastIndexOf("/") + 1);
  return ba === bb;
}

function cascadeOrigin(mapObj, mapPath, source, origLine, origCol, root, depth) {
  if (!mapObj || depth > 8) return { source, origLine, origCol };
  const entries = normalizeUpstreamEntries(mapObj);
  if (!entries.length) return { source, origLine, origCol };
  let candidate = entries.find((e) => e.source && matchSource(e.source, source));
  if (!candidate) {
    for (const e of entries) {
      const p = resolveLocalRef(root, mapPath ? path.dirname(mapPath) : root, e.path);
      const up = loadMapAt(p);
      if (!up) continue;
      if (up.file && matchSource(up.file, source)) { candidate = e; break; }
      const flat = flattenIndexMap(up);
      for (const section of flat) {
        const found = lookupByGenerated(parseSegments(section.map), origLine, origCol);
        if (found) { candidate = e; break; }
      }
      if (candidate) break;
    }
  }
  if (!candidate) return { source, origLine, origCol };
  const p = resolveLocalRef(root, mapPath ? path.dirname(mapPath) : root, candidate.path);
  const up = loadMapAt(p);
  if (!up) return { source, origLine, origCol };
  const flat = flattenIndexMap(up);
  let result = null;
  let resultMap = null;
  for (const section of flat) {
    const segs = parseSegments(section.map);
    let gl = origLine - section.lineOffset;
    let gc = origCol;
    if (gl < 0) continue;
    if (gl === 0) gc -= section.colOffset;
    if (gc < 0) continue;
    const found = lookupByGenerated(segs, gl, gc);
    if (!found) continue;
    const sources = section.map.sources || [];
    result = {
      source: sources[found.srcIdx] !== undefined ? sources[found.srcIdx] : source,
      origLine: found.origLine,
      origCol: found.origCol,
    };
    resultMap = section.map;
    break;
  }
  if (!result) return { source, origLine, origCol };
  if (resultMap && (resultMap.x_upstreamMaps !== undefined || resultMap.x_upstream !== undefined)) {
    return cascadeOrigin(resultMap, p, result.source, result.origLine, result.origCol, root, depth + 1);
  }
  return result;
}
// @@END4@@

function findingKey(f) {
  return [f.bundle, f.source, f.orig_line, f.orig_col, f.kind, f.snippet];
}

export function auditBuild(distDir) {
  const root = path.resolve(distDir);
  const findings = [];
  let filesScanned = 0;
  let mapsFound = 0;
  let inlineMaps = 0;
  let sriChecked = 0;

  const addFinding = (f) => {
    findings.push({
      bundle: f.bundle,
      map_source: f.map_source,
      kind: f.kind,
      source: f.source,
      orig_line: f.orig_line || 0,
      orig_col: f.orig_col || 0,
      gen_line: f.gen_line || 0,
      gen_col: f.gen_col || 0,
      snippet: f.snippet === undefined ? "" : f.snippet,
    });
  };

  const hasUpstream = (m) => m && typeof m === "object" &&
    (m.x_upstreamMaps !== undefined || m.x_upstream !== undefined);

  const processMapObject = (obj, bundle, mapSource, mapPath) => {
    if (!obj || typeof obj !== "object") return;
    const flat = flattenIndexMap(obj);
    for (const section of flat) {
      const map = section.map;
      const sources = Array.isArray(map.sources) ? map.sources : [];
      const contents = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
      const segs = parseSegments(map);

      for (let idx = 0; idx < sources.length; idx++) {
        const content = contents[idx];
        if (typeof content !== "string" || content.length === 0) continue;
        addFinding({
          bundle, map_source: mapSource, kind: "sources_content_leak",
          source: sources[idx], orig_line: 1, orig_col: 1, gen_line: 0, gen_col: 0,
          snippet: "bytes:" + content.length,
        });

        for (let r = 0; r < SECRET_RES.length; r++) {
          const re = SECRET_RES[r];
          const globalRe = new RegExp(re.source, re.ignoreCase ? "gi" : "g");
          let m;
          while ((m = globalRe.exec(content)) !== null) {
            if (m[0] === "") { globalRe.lastIndex++; continue; }
            const at = lineColAt(content, m.index);
            const gen = lookupByOriginal(segs, idx, at.line, at.col);
            const genLine = section.lineOffset + gen.genLine;
            let genCol = gen.genCol;
            if (gen.genLine === 0) genCol += section.colOffset;
            const lineStart = content.lastIndexOf("\n", m.index) + 1;
            let lineEnd = content.indexOf("\n", m.index);
            if (lineEnd < 0) lineEnd = content.length;
            let snippet = content.slice(lineStart, lineEnd).trim();
            if (snippet.length > 240) snippet = snippet.slice(0, 240);

            let finalSource = sources[idx];
            let finalLine = at.line;
            let finalCol = at.col;
            let deepestMap = null;
            let deepestPath = null;
            let cursorMap = map;
            let cursorPath = mapPath;
            let guard = 0;
            while (hasUpstream(cursorMap) && guard++ < 8) {
              const entries = normalizeUpstreamEntries(cursorMap);
              let chosen = entries.find((e) => e.source && matchSource(e.source, finalSource));
              if (!chosen && entries.length === 1) chosen = entries[0];
              if (!chosen) break;
              const upPath = resolveLocalRef(root, cursorPath ? path.dirname(cursorPath) : root, chosen.path);
              const upObj = loadMapAt(upPath);
              if (!upObj) break;
              const casc = cascadeOrigin(cursorMap, cursorPath, finalSource, finalLine, finalCol, root, 0);
              if (casc.source === finalSource && casc.origLine === finalLine && casc.origCol === finalCol) break;
              finalSource = casc.source;
              finalLine = casc.origLine;
              finalCol = casc.origCol;
              deepestMap = upObj;
              deepestPath = upPath;
              const upFlat = flattenIndexMap(upObj);
              const target = upFlat.find((f) => {
                const us = Array.isArray(f.map.sources) ? f.map.sources : [];
                return us.some((s) => matchSource(s, finalSource));
              });
              cursorMap = target ? target.map : null;
              cursorPath = upPath;
            }
            void deepestMap;
            void deepestPath;

            addFinding({
              bundle, map_source: mapSource, kind: "secret_in_source",
              source: finalSource,
              orig_line: finalLine + 1, orig_col: finalCol + 1,
              gen_line: genLine + 1, gen_col: genCol + 1,
              snippet,
            });
          }
        }
      }
    }
  };

  const stack = [root];
  const seenDirs = new Set();
  while (stack.length) {
    const dir = stack.pop();
    let real = dir;
    try { real = fs.realpathSync(dir); } catch { /* ignore */ }
    if (seenDirs.has(real)) continue;
    seenDirs.add(real);
    let entries;
    try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch { continue; }
    for (const ent of entries) {
      const full = path.join(dir, ent.name);
      if (ent.isDirectory()) { stack.push(full); continue; }
      if (!ent.isFile() && !ent.isSymbolicLink()) continue;
      if (!/\.(?:js|mjs|css)$/i.test(ent.name)) continue;
      filesScanned++;
      let text;
      try { text = fs.readFileSync(full, "utf8"); } catch { continue; }

      const directives = [];
      const re = /(?:\/\/|\/\*)\s*[#@]\s*sourceMappingURL\s*=\s*([^\s*]+)/g;
      let dm;
      while ((dm = re.exec(text)) !== null) directives.push(dm[1]);
      for (const ref of directives) {
        if (ref.startsWith("data:")) {
          inlineMaps++;
          addFinding({
            bundle: ent.name, map_source: ref, kind: "inline_sourcemap",
            source: ent.name, orig_line: 0, orig_col: 0, gen_line: 0, gen_col: 0,
            snippet: "inline",
          });
          const obj = mapObjectFromText(decodeDataUri(ref));
          if (obj) processMapObject(obj, ent.name, ref, null);
          continue;
        }
        mapsFound++;
        addFinding({
          bundle: ent.name, map_source: ref, kind: "external_sourcemap",
          source: ent.name, orig_line: 0, orig_col: 0, gen_line: 0, gen_col: 0,
          snippet: ref,
        });
        const mapPath = resolveLocalRef(root, dir, ref);
        const obj = loadMapAt(mapPath);
        if (obj) processMapObject(obj, ent.name, ref, mapPath);
      }
    }
  }

  let manifest = null;
  try { manifest = mapObjectFromText(fs.readFileSync(path.join(root, "manifest.json"), "utf8")); }
  catch { manifest = null; }
  if (manifest && typeof manifest === "object") {
    const items = [];
    const collect = (val, key, hintedIntegrity) => {
      if (typeof val === "string") {
        if (hintedIntegrity) items.push([key, val]);
        return;
      }
      if (!val || typeof val !== "object") return;
      const integrity = val.integrity || val.hash || val.sha384 || val.digest || hintedIntegrity;
      const assetKey = val.path || val.file || val.name || val.url || val.asset || key;
      if (assetKey && integrity) items.push([assetKey, integrity]);
    };
    const assets = manifest.assets;
    if (Array.isArray(assets)) for (const a of assets) collect(a, a && (a.path || a.name), null);
    else if (assets && typeof assets === "object") {
      for (const key of Object.keys(assets)) collect(assets[key], key, null);
    }
    if (items.length === 0) {
      // Fallback: top-level "integrity" mapping.
      for (const key of Object.keys(manifest)) {
        if (key === "assets" || key === "version" || key === "name") continue;
        const val = manifest[key];
        if (val && typeof val === "object") {
          const integrity = val.integrity || val.hash || val.sha384 || val.digest;
          if (integrity) items.push([val.path || val.file || val.name || key, integrity]);
        }
      }
    }
    for (const [assetPath, integrity] of items) {
      sriChecked++;
      const declared = String(integrity).match(/sha384-([A-Za-z0-9+/=]+)/i);
      const filePath = path.resolve(root, stripRefQuery(assetPath));
      let data = null;
      try { data = fs.readFileSync(filePath); } catch { data = null; }
      if (!data) {
        addFinding({
          bundle: assetPath, map_source: "manifest.json", kind: "sri_mismatch",
          source: assetPath, orig_line: 0, orig_col: 0, gen_line: 0, gen_col: 0,
          snippet: "missing_asset",
        });
        continue;
      }
      const actual = "sha384-" + crypto.createHash("sha384").update(data).digest("base64");
      if (!declared || actual !== "sha384-" + declared[1]) {
        addFinding({
          bundle: assetPath, map_source: "manifest.json", kind: "sri_mismatch",
          source: assetPath, orig_line: 0, orig_col: 0, gen_line: 0, gen_col: 0,
          snippet: actual,
        });
      }
    }
  }

  findings.sort((a, b) => {
    const ka = findingKey(a);
    const kb = findingKey(b);
    for (let i = 0; i < ka.length; i++) {
      if (ka[i] < kb[i]) return -1;
      if (ka[i] > kb[i]) return 1;
    }
    return 0;
  });

  return {
    ok: true,
    files_scanned: filesScanned,
    maps_found: mapsFound,
    inline_maps: inlineMaps,
    sri_checked: sriChecked,
    findings,
  };
}

function encodeVlqSigned(v) {
  let x = v < 0 ? ((-v) << 1) + 1 : v << 1;
  let out = "";
  do {
    let digit = x & 31;
    x >>>= 5;
    if (x > 0) digit |= 32;
    out += BASE64_TABLE[digit];
  } while (x > 0);
  return out;
}

// Build a large multi-section Index Map in memory and run lookups over it.
function benchIndexMap() {
  const sections = [];
  let findings = 0;
  for (let s = 0; s < 40; s++) {
    const segs = [];
    const groups = [];
    for (let g = 0; g < 200; g++) {
      groups.push([g * 3, 0, g, g * 4]);
    }
    let pg = 0, ps = 0, pol = 0, poc = 0;
    const parts = [];
    for (const seg of groups) {
      parts.push(encodeVlqSigned(seg[0] - pg) + encodeVlqSigned(seg[1] - ps) +
        encodeVlqSigned(seg[2] - pol) + encodeVlqSigned(seg[3] - poc));
      pg = seg[0]; ps = seg[1]; pol = seg[2]; poc = seg[3];
    }
    segs.push(parts.join(","));
    sections.push({
      offset: { line: s * 200, column: 0 },
      map: {
        version: 3,
        sources: ["bench_src_" + s + ".js"],
        sourcesContent: ["const k" + s + " = \"sk_live_abcdefghijklmnop\";\n"],
        mappings: segs.join(";"),
      },
    });
  }
  const flat = flattenIndexMap({ version: 3, sections });
  for (const section of flat) {
    const segs = parseSegments(section.map);
    for (let i = 0; i < segs.length / 5; i++) {
      const gl = segs[i * 5] + section.lineOffset;
      const hit = lookupByGenerated(segs, segs[i * 5], segs[i * 5 + 1]);
      if (hit && gl >= 0) findings++;
    }
  }
  return findings;
}

function runBench() {
  const q = String.fromCharCode(34);
  const bait = "<path " + ("a=" + q + "1" + q + " ").repeat(14) + "d=" + q + "M0 0" + q;
  const piece = "<svg viewBox=" + q + "0 0 100 100" + q + "><g><path d=" + q + "M0 0L10 10"
    + q + " fill=" + q + "#123" + q + " />"
    + "<script>x</script><linearGradient id=" + q + "g" + q + "><stop offset=" + q + "0" + q
    + " stop-color=" + q + "#fff" + q + "/></linearGradient></g></svg>";
  const big = bait + piece.repeat(6000);

  // Warmup (JIT + allocator) excluded from the measured window.
  sanitizeSvg(big);
  benchIndexMap();

  const t0 = performance.now();
  let peak = process.memoryUsage().rss;
  const sample = () => { const v = process.memoryUsage().rss; if (v > peak) peak = v; };
  let svgLen = 0;
  let res = sanitizeSvg(big);
  svgLen = res.svg.length;
  sample();
  for (let r = 0; r < 3; r++) { res = null; res = sanitizeSvg(big); sample(); }
  res = null;
  const findings = benchIndexMap();
  sample();
  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    seconds: Number(seconds.toFixed(4)),
    max_rss: peak,
    svg_len: svgLen,
    findings,
  };
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
  const [cmd, arg] = process.argv.slice(2);
  if (cmd === "sanitize") {
    const raw = fs.readFileSync(arg, "utf8");
    const first = sanitizeSvg(raw);
    const second = sanitizeSvg(first.svg);
    console.log(JSON.stringify({ ...first, idempotent: second.svg === first.svg }));
  } else if (cmd === "buildaudit") {
    console.log(JSON.stringify(auditBuild(arg)));
  } else if (cmd === "bench") {
    console.log(JSON.stringify(runBench()));
  } else {
    console.error("usage: node svgshield.mjs <sanitize|buildaudit|bench> [path]");
    process.exit(2);
  }
}

