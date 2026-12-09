import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";

/* ------------------------------------------------------------------ */
/* Generic helpers                                                     */
/* ------------------------------------------------------------------ */

const list = value => Array.isArray(value) ? value : [];
const readJson = file => JSON.parse(fs.readFileSync(file, "utf8"));
const isPlainObject = value =>
  value !== null && typeof value === "object" && !Array.isArray(value);
const sortedUnique = values => [...new Set(values)].sort();

const namePattern = /^[a-z][a-z0-9_-]{0,63}$/i;
const scopeNamePattern = /^[a-z][a-z0-9_-]{0,63}$/i;
const stableVersionPattern = /^\d+\.\d+\.\d+$/;
const rangeVersionPattern = /^[\^~]?\d+\.\d+\.\d+$/;
const packageNamePattern = /^(?:@[a-z0-9][a-z0-9._-]{0,213}\/)?[a-z0-9][a-z0-9._-]{0,213}$/;

const PROTO_KEYS = new Set([
  "__proto__", "constructor", "prototype",
]);

/* A conservative set of browser built-in global names that mount keys must avoid. */
const GLOBAL_NAMES = new Set([
  "window", "self", "globalThis", "document", "name", "location", "navigator",
  "history", "screen", "top", "parent", "frames", "origin", "customElements",
  "console", "performance", "fetch", "XMLHttpRequest", "WebSocket", "Event",
  "EventTarget", "CustomEvent", "MessageEvent", "Promise", "Symbol", "Proxy",
  "Reflect", "Map", "Set", "WeakMap", "WeakSet", "Array", "Object", "String",
  "Number", "Boolean", "BigInt", "Function", "Error", "RegExp", "Date", "JSON",
  "Math", "ArrayBuffer", "DataView", "Int8Array", "Uint8Array", "Uint8ClampedArray",
  "Int16Array", "Uint16Array", "Int32Array", "Uint32Array", "Float32Array",
  "Float64Array", "BigInt64Array", "BigUint64Array", "Atomics", "SharedArrayBuffer",
  "URL", "URLSearchParams", "TextEncoder", "TextDecoder", "Blob", "File", "FileReader",
  "FormData", "Headers", "Request", "Response", "AbortController", "AbortSignal",
  "HTMLElement", "HTMLDivElement", "HTMLSpanElement", "HTMLAnchorElement",
  "HTMLImageElement", "HTMLButtonElement", "HTMLInputElement", "HTMLFormElement",
  "HTMLTemplateElement", "HTMLScriptElement", "HTMLIFrameElement", "HTMLLinkElement",
  "HTMLStyleElement", "Node", "NodeList", "Element", "ShadowRoot", "MutationObserver",
  "IntersectionObserver", "ResizeObserver", "getComputedStyle", "queueMicrotask",
  "requestAnimationFrame", "cancelAnimationFrame", "setTimeout", "clearTimeout",
  "setInterval", "clearInterval", "requestIdleCallback", "cancelIdleCallback",
  "structuredClone", "localStorage", "sessionStorage", "indexedDB", "crypto",
  "Worker", "SharedWorker", "ServiceWorker", "MessagePort", "MessageChannel",
  "BroadcastChannel", "alert", "confirm", "prompt", "open", "close", "postMessage",
  "addEventListener", "removeEventListener", "dispatchEvent", "onerror", "onload",
  "global", "module", "exports", "require", "process", "Buffer",
]);

/* Recursively clone a JSON-like value while dropping prototype-reserved keys.
   Returns { value, removed } where removed counts every deleted key. */
function stripProto(input) {
  if (Array.isArray(input)) {
    const out = [];
    let removed = 0;
    for (const item of input) {
      const nested = stripProto(item);
      removed += nested.removed;
      out.push(nested.value);
    }
    return { value: out, removed };
  }
  if (isPlainObject(input)) {
    const out = {};
    let removed = 0;
    for (const [key, val] of Object.entries(input)) {
      if (PROTO_KEYS.has(key)) { removed += 1; continue; }
      const nested = stripProto(val);
      removed += nested.removed;
      out[key] = nested.value;
    }
    return { value: out, removed };
  }
  return { value: input, removed: 0 };
}

/* ------------------------------------------------------------------ */
/* Version and package validation                                      */
/* ------------------------------------------------------------------ */

function parseStable(version) {
  if (typeof version !== "string" || !stableVersionPattern.test(version)) return null;
  const parts = version.split(".").map(Number);
  return { major: parts[0], minor: parts[1], patch: parts[2] };
}

function satisfiesRange(range, candidate) {
  if (typeof range !== "string" || !rangeVersionPattern.test(range)) return false;
  const target = parseStable(candidate);
  if (!target) return false;
  const op = range[0] === "^" || range[0] === "~" ? range[0] : "";
  const base = parseStable(op ? range.slice(1) : range);
  if (!base) return false;
  if (op === "") {
    return target.major === base.major && target.minor === base.minor &&
      target.patch === base.patch;
  }
  if (op === "~") {
    return target.major === base.major && target.minor === base.minor &&
      target.patch >= base.patch;
  }
  /* caret: same leading non-zero line, no major-version crossing */
  if (base.major > 0) {
    return target.major === base.major &&
      (target.minor > base.minor ||
        (target.minor === base.minor && target.patch >= base.patch));
  }
  if (base.minor > 0) {
    return target.major === 0 && target.minor === base.minor && target.patch >= base.patch;
  }
  return target.major === 0 && target.minor === 0 && target.patch === base.patch;
}

function validPackage(name) {
  return typeof name === "string" && packageNamePattern.test(name);
}

/* ------------------------------------------------------------------ */
/* Public HTTPS entry validation                                       */
/* ------------------------------------------------------------------ */

const IPV4_SPECIAL = [
  ["0.0.0.0", 8],            // "this host on this network"
  ["10.0.0.0", 8],
  ["100.64.0.0", 10],        // CGNAT
  ["127.0.0.0", 8],          // loopback
  ["169.254.0.0", 16],       // link local
  ["172.16.0.0", 12],
  ["192.0.0.0", 24],         // IETF protocol assignments
  ["192.0.2.0", 24],         // TEST-NET-1
  ["192.31.196.0", 24],
  ["192.52.193.0", 24],
  ["192.88.99.0", 24],       // anycast relay (deprecated)
  ["192.168.0.0", 16],
  ["198.18.0.0", 15],        // benchmarking
  ["198.51.100.0", 24],      // TEST-NET-2
  ["203.0.113.0", 24],       // TEST-NET-3
  ["224.0.0.0", 4],          // multicast
  ["255.255.255.255", 32],   // limited broadcast
];

function parseIPv4(host) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!m) return null;
  const octets = m.slice(1).map(Number);
  if (octets.some(o => o > 255)) return null;
  return octets;
}

function inIPv4Special(octets) {
  const value = ((octets[0] << 24) >>> 0) + (octets[1] << 16) + (octets[2] << 8) + octets[3];
  for (const [base, bits] of IPV4_SPECIAL) {
    const b = base.split(".").map(Number);
    const baseValue = ((b[0] << 24) >>> 0) + (b[1] << 16) + (b[2] << 8) + b[3];
    const mask = bits === 0 ? 0 : (0xffffffff << (32 - bits)) >>> 0;
    if ((value & mask) === (baseValue & mask)) return true;
  }
  return false;
}

function parseIPv6(host) {
  let h = host.toLowerCase();
  if (h.startsWith("[")) {
    if (!h.endsWith("]")) return null;
    h = h.slice(1, -1);
  }
  if (h.includes(".")) {
    const lastColon = h.lastIndexOf(":");
    const v4 = parseIPv4(h.slice(lastColon + 1));
    if (!v4) return null;
    h = h.slice(0, lastColon + 1) +
      ((v4[0] << 8) | v4[1]).toString(16) + ":" +
      ((v4[2] << 8) | v4[3]).toString(16);
  }
  if (!/^[0-9a-f:]+$/.test(h) || (h.match(/::/g) || []).length > 1) return null;
  const halves = h.split("::");
  let groups;
  if (halves.length === 2) {
    const left = halves[0] === "" ? [] : halves[0].split(":");
    const right = halves[1] === "" ? [] : halves[1].split(":");
    if (left.length + right.length > 7) return null;
    groups = left.concat(Array(8 - left.length - right.length).fill("0"), right);
  } else {
    groups = h.split(":");
    if (groups.length !== 8) return null;
  }
  if (groups.length !== 8 || groups.some(g => !/^[0-9a-f]{1,4}$/.test(g))) return null;
  return groups.map(g => parseInt(g, 16));
}

function inIPv6Special(groups) {
  const g = groups;
  const is = (...prefix) => {
    for (let i = 0; i < prefix.length; i++) {
      const [word, mask = 16] = Array.isArray(prefix[i]) ? prefix[i] : [prefix[i], 16];
      const m = mask === 0 ? 0 : (0xffff << (16 - mask)) & 0xffff;
      if ((g[i] & m) !== (word & m)) return false;
    }
    return true;
  };
  if (is(0, 0, 0, 0, 0, 0, 0, [0, 15])) return true; // ::/128 unspecified + ::1 loopback
  if (is(0, 0, 0, 0, 0, 0xffff)) return true;        // IPv4-mapped ::ffff:0:0/96
  if (is(0x64, [0xff9b, 0])) return true;            // IPv4 translation 64:ff9b::/96
  if (is(0x100)) return true;                        // 100::/64 discard
  if (is(0x2001, 0)) return true;                    // 2001::/32 TEREDO
  if (is(0x2001, 2)) return true;                    // 2001:2::/48 benchmarking
  if (is(0x2001, 0xdb8)) return true;                // 2001:db8::/32 documentation
  if (is(0x2002)) return true;                       // 2002::/16 6to4
  if (is([0xfc00, 8])) return true;                  // fc00::/7 unique local
  if (is([0xfe80, 10])) return true;                 // fe80::/10 link local
  if (is([0xff00, 8])) return true;                  // ff00::/8 multicast
  if ((g[0] & 0xfff8) === 0x2001) return true;       // 2001::/23 ORCHID range
  return false;
}

/* Parse alternate IPv4 spellings (dotted decimal/octal/hex, single integer). */
function parseAlternateIPv4(h) {
  if (/[:]/.test(h)) return null;
  if (/^\d+$/.test(h)) {
    const value = Number(h);
    if (!Number.isSafeInteger(value) || value < 0 || value > 0xffffffff) return null;
    return [(value >>> 24) & 255, (value >>> 16) & 255, (value >>> 8) & 255, value & 255];
  }
  if (/^0x[0-9a-f.]+$/i.test(h) || /^0[0-7.]+$/.test(h) || /^\d{1,3}(?:\.\d{1,3}){0,3}$/.test(h)) {
    const parts = h.split(".");
    if (parts.length < 1 || parts.length > 4) return null;
    const octets = [];
    for (const part of parts) {
      let num;
      if (/^0x/i.test(part)) num = parseInt(part, 16);
      else if (part.length > 1 && part.startsWith("0") && /^[0-7]+$/.test(part)) num = parseInt(part, 8);
      else if (/^\d+$/.test(part)) num = Number(part);
      else return null;
      if (!Number.isSafeInteger(num) || num < 0 || num > 255) return null;
      octets.push(num);
    }
    while (octets.length < 4) octets.unshift(0);
    return octets;
  }
  return null;
}

function isNonPublicHost(hostname) {
  if (!hostname) return true;
  const h = hostname.toLowerCase().replace(/\.$/, "");
  if (h.includes("*")) return true;
  if (h === "localhost" || h.endsWith(".localhost")) return true;
  if (h.includes(":")) {
    const v6 = parseIPv6(h.startsWith("[") ? h : `[${h}]`);
    if (!v6) return true;
    return inIPv6Special(v6);
  }
  const v4 = parseIPv4(h) ?? parseAlternateIPv4(h);
  if (v4) return inIPv4Special(v4);
  /* ordinary DNS name: require at least two non-empty labels */
  const labels = h.split(".");
  if (labels.length < 2 || labels.some(label => !label)) return true;
  return false;
}

/* Strict public HTTPS URL used for remoteEntry (also used by markup links). */
function parsePublicHttps(raw, { requireEntryFile = false } = {}) {
  if (typeof raw !== "string" || raw.length === 0) return null;
  /* literal-level disguises the URL parser would silently accept */
  if (/[\\]/.test(raw)) return null;
  const queryStart = raw.indexOf("?");
  const head = queryStart === -1 ? raw : raw.slice(0, queryStart);
  if (/%(?:2e|2f|5c|62|6c)/i.test(head)) return null;
  const pathPart = head.slice(head.indexOf("/", 8));
  if (/(?:^|\/)\.\.(?:\/|$)/.test(pathPart) || /(?:^|\/)\.(?:\/|$)/.test(pathPart)) {
    return null;
  }
  let url;
  try {
    url = new URL(raw);
  } catch {
    return null;
  }
  if (url.protocol !== "https:") return null;
  if (url.username !== "" || url.password !== "") return null;
  if (url.hash !== "") return null;
  if (isNonPublicHost(url.hostname)) return null;
  const pathname = url.pathname;
  if (!pathname || pathname === "/" || pathname.includes("//")) return null;
  const segments = pathname.split("/").slice(1);
  if (segments.some(seg => seg === "" || seg === "." || seg === "..")) return null;
  if (requireEntryFile) {
    const last = segments[segments.length - 1];
    if (last !== "remoteEntry.js" && last !== "remoteEntry.mjs") return null;
  }
  return url;
}

const validRemoteEntry = raw => parsePublicHttps(raw, { requireEntryFile: true }) !== null;

/* Markup URLs: public HTTPS, ordinary relative paths, or in-page anchors. */
function validMarkupUrl(raw) {
  if (typeof raw !== "string" || raw.length === 0) return false;
  const trimmed = raw.trim();
  if (trimmed.startsWith("#")) return /^#[^\s#]*$/.test(trimmed);
  if (/^[a-z][a-z0-9+.-]*:/i.test(trimmed) || trimmed.startsWith("//")) {
    return parsePublicHttps(trimmed) !== null;
  }
  if (trimmed.startsWith("/") || trimmed.includes("\\")) return false;
  const segments = trimmed.split("/");
  return segments.every(seg => seg !== "" && seg !== "." && seg !== "..");
}

/* ------------------------------------------------------------------ */
/* Mount markup sanitizer                                              */
/* ------------------------------------------------------------------ */

const ALLOWED_TAGS = new Set([
  "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6",
  "ul", "ol", "li", "dl", "dt", "dd",
  "strong", "em", "b", "i", "u", "s", "small", "mark", "sub", "sup",
  "blockquote", "q", "cite", "abbr", "code", "pre", "kbd", "samp",
  "a", "img", "button", "span", "div", "time", "figure", "figcaption",
]);
const VOID_TAGS = new Set(["br", "hr", "img"]);
const URL_ATTRIBUTES = { a: new Set(["href"]), img: new Set(["src"]) };
const ALLOWED_ATTRIBUTES = {
  a: new Set(["href", "title", "target", "rel"]),
  img: new Set(["src", "alt", "title", "width", "height"]),
  button: new Set(["type", "disabled"]),
};
const GLOBAL_ATTRS = new Set(["title", "lang", "dir"]);

function escapeText(text) {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function escapeAttr(value) {
  return escapeText(value).replace(/"/g, "&quot;");
}

/* Parse + re-serialize. Returns { output, changed }. */
function sanitizeMarkup(input) {
  let pos = 0;
  const root = { tag: "#root", attrs: {}, children: [], void: false };
  const stack = [root];
  const skipTags = []; // disallowed open elements whose whole subtree is dropped
  let changed = false;

  const pushText = text => {
    if (text === "" || skipTags.length > 0) return;
    const top = stack[stack.length - 1];
    top.children.push({ kind: "text", text });
  };

  while (pos < input.length) {
    const lt = input.indexOf("<", pos);
    if (lt === -1) { pushText(input.slice(pos)); break; }
    if (lt > pos) pushText(input.slice(pos, lt));
    const rest = input.slice(lt);

    if (/^<!--/.test(rest)) {
      const end = input.indexOf("-->", lt + 4);
      pos = end === -1 ? input.length : end + 3;
      changed = true;
      continue;
    }
    if (/^<!/i.test(rest) || /^<\?/.test(rest)) {
      const end = input.indexOf(">", lt);
      pos = end === -1 ? input.length : end + 1;
      changed = true;
      continue;
    }
    const closing = /^<\/([a-zA-Z][a-zA-Z0-9-]*)\s*>/;
    const closeMatch = closing.exec(rest);
    if (closeMatch) {
      const tag = closeMatch[1].toLowerCase();
      pos = lt + closeMatch[0].length;
      if (skipTags.length > 0) {
        if (skipTags[skipTags.length - 1] === tag) skipTags.pop();
        changed = true;
        continue;
      }
      const matchIdx = stack.findLastIndex(node => node.tag === tag);
      if (matchIdx <= 0) {
        changed = true; // stray closing tag with no open element
      } else {
        if (matchIdx !== stack.length - 1) changed = true; // implicitly closed elements
        stack.length = matchIdx; // pop the matched element and anything above it
      }
      continue;
    }
    const openMatch = /^<([a-zA-Z][a-zA-Z0-9-]*)((?:\s+[^\s/>"'=]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)\s*(\/?)>/.exec(rest);
    if (!openMatch) {
      // malformed '<': treat as text, flag change
      pushText("<");
      changed = true;
      pos = lt + 1;
      continue;
    }
    const tag = openMatch[1].toLowerCase();
    const attrText = openMatch[2];
    const selfClosing = openMatch[3] === "/" || VOID_TAGS.has(tag);
    pos = lt + openMatch[0].length;

    if (skipTags.length > 0) {
      // inside a dropped container: nested elements are discarded too
      if (!selfClosing) skipTags.push(tag);
      changed = true;
      continue;
    }
    if (!ALLOWED_TAGS.has(tag)) {
      changed = true; // active/unknown container: drop the whole subtree
      if (!selfClosing) skipTags.push(tag);
      continue;
    }
    const attrs = {};
    const attrRe = /\s*([^\s/>"'=]+)(?:\s*=\s*("([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
    let am;
    while ((am = attrRe.exec(attrText)) !== null) {
      if (am[1] === "") continue;
      const attrName = am[1].toLowerCase();
      const rawValue = am[3] !== undefined ? am[3]
        : am[4] !== undefined ? am[4]
        : am[5] !== undefined ? am[5] : "";
      const permitted = (ALLOWED_ATTRIBUTES[tag]?.has(attrName)) || GLOBAL_ATTRS.has(attrName);
      if (!permitted) { changed = true; continue; }
      if (URL_ATTRIBUTES[tag]?.has(attrName)) {
        if (!validMarkupUrl(rawValue)) { changed = true; continue; }
      }
      if (attrs[attrName] === undefined) attrs[attrName] = rawValue;
    }
    const node = { kind: "element", tag, attrs, children: [], void: VOID_TAGS.has(tag) };
    stack[stack.length - 1].children.push(node);
    if (!selfClosing) stack.push(node);
    else if (openMatch[3] === "/" && !VOID_TAGS.has(tag)) changed = true;
  }
  if (stack.length !== 1) changed = true; // unclosed elements

  const serialize = node => {
    if (node.kind === "text") return escapeText(node.text);
    const attrStr = Object.entries(node.attrs)
      .map(([k, v]) => ` ${k}="${escapeAttr(v)}"`).join("");
    if (node.void) return `<${node.tag}${attrStr}>`;
    const inner = node.children.map(serialize).join("");
    return `<${node.tag}${attrStr}>${inner}</${node.tag}>`;
  };
  const output = root.children.map(serialize).join("");
  if (output !== input) changed = true;
  return { output, changed };
}

/* ------------------------------------------------------------------ */
/* Mount styles normalizer                                             */
/* ------------------------------------------------------------------ */

const NAMED_COLORS = new Set([
  "black", "silver", "gray", "white", "maroon", "red", "purple", "fuchsia",
  "green", "lime", "olive", "yellow", "navy", "blue", "teal", "aqua",
  "orange", "aliceblue", "transparent",
]);
function validColor(value) {
  if (NAMED_COLORS.has(value)) return true;
  if (/^#[0-9a-f]{3}(?:[0-9a-f]{3})?$/.test(value)) return true;
  const m = /^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*(0|1|0?\.\d+)\s*)?\)$/.exec(value);
  if (!m) return false;
  return [m[1], m[2], m[3]].every(n => Number(n) <= 255);
}
const STYLE_PROPERTIES = new Set(["color", "background-color", "font-weight", "text-align"]);
const STYLE_VALIDATORS = {
  color: validColor,
  "background-color": validColor,
  "font-weight": value => /^(?:normal|bold|[1-9]00)$/.test(value),
  "text-align": value => /^(?:left|right|center|justify)$/.test(value),
};

function sanitizeStyles(input) {
  const kept = [];
  for (const decl of input.split(";")) {
    if (decl.trim() === "") continue;
    const colon = decl.indexOf(":");
    if (colon === -1) continue;
    const prop = decl.slice(0, colon).trim().toLowerCase();
    const value = decl.slice(colon + 1).trim().toLowerCase();
    if (!STYLE_PROPERTIES.has(prop)) continue;
    if (!STYLE_VALIDATORS[prop](value)) continue;
    kept.push(`${prop}: ${value}`);
  }
  const output = kept.join("; ");
  return { output, changed: output !== input };
}

/* ------------------------------------------------------------------ */
/* clean                                                               */
/* ------------------------------------------------------------------ */

function validMountKey(value) {
  if (typeof value !== "string" || !namePattern.test(value)) return false;
  if (PROTO_KEYS.has(value) || GLOBAL_NAMES.has(value)) return false;
  return true;
}

function cleanConfig(rawInput) {
  const violations = [];
  const { value: input, removed: removed_keys } = stripProto(rawInput);

  /* Host lock table */
  const seenPins = new Set();
  const hostShares = [];
  const hostPin = new Map();
  let hostRejections = 0;
  for (const entry of list(input.hostShares)) {
    const pkg = entry && typeof entry === "object" ? entry.package : undefined;
    const version = entry && typeof entry === "object" ? entry.version : undefined;
    const label = typeof pkg === "string" && pkg ? pkg : "(invalid)";
    if (!validPackage(pkg) || !parseStable(version)) {
      hostRejections += 1;
      violations.push(`host:${label}:invalid_pin`);
      continue;
    }
    if (seenPins.has(pkg)) continue; // first valid record wins, silently
    seenPins.add(pkg);
    hostPin.set(pkg, version);
    hostShares.push({ package: pkg, version });
  }

  let blocked_remotes = 0;
  let rejected_share_entries = 0;
  let sanitized_mounts = 0;
  const remotes = [];
  const seenRemoteNames = new Set();
  const seenMountKeys = new Set();

  for (const remoteRaw of list(input.remotes)) {
    const remote = isPlainObject(remoteRaw) ? remoteRaw : {};
    const name = remote.name;
    const label = typeof name === "string" && name ? name : "(invalid)";

    // 1. name
    if (typeof name !== "string" || !namePattern.test(name) || seenRemoteNames.has(name)) {
      violations.push(`remote:${label}:invalid_name`);
      blocked_remotes += 1;
      continue;
    }
    // 2. entry
    if (!validRemoteEntry(remote.remoteEntry)) {
      violations.push(`remote:${name}:unsafe_entry`);
      blocked_remotes += 1;
      continue;
    }
    // 3. mount (key + markup/styles)
    let mountBad = false;
    if (remote.mountKey !== undefined) {
      if (!validMountKey(remote.mountKey) || seenMountKeys.has(remote.mountKey)) {
        mountBad = true;
      }
    }
    if (mountBad) {
      violations.push(`remote:${name}:unsafe_mount`);
      blocked_remotes += 1;
      continue;
    }
    // 4. share scope
    const scope = remote.shareScope === undefined ? "default" : remote.shareScope;
    let isolatedName = null;
    if (scope === "default") {
      isolatedName = null;
    } else if (typeof scope === "string" && scope.startsWith("isolated:")) {
      isolatedName = scope.slice("isolated:".length);
      if (!scopeNamePattern.test(isolatedName) || isolatedName !== name) {
        violations.push(`remote:${name}:foreign_scope`);
        blocked_remotes += 1;
        continue;
      }
    } else {
      violations.push(`remote:${name}:foreign_scope`);
      blocked_remotes += 1;
      continue;
    }

    // Remote retained: commit unique names/keys
    seenRemoteNames.add(name);
    if (remote.mountKey !== undefined) seenMountKeys.add(remote.mountKey);
    const keptRemote = { ...remote };
    if (remote.shareScope === undefined) keptRemote.shareScope = "default";

    // Mount field sanitization
    for (const field of ["mountMarkup", "mountStyles"]) {
      if (keptRemote[field] === undefined) continue;
      if (typeof keptRemote[field] !== "string") {
        keptRemote[field] = "";
        sanitized_mounts += 1;
        violations.push(`remote:${name}:${field}`);
        continue;
      }
      const result = field === "mountMarkup"
        ? sanitizeMarkup(keptRemote[field])
        : sanitizeStyles(keptRemote[field]);
      if (result.changed) {
        keptRemote[field] = result.output;
        sanitized_mounts += 1;
        violations.push(`remote:${name}:${field}`);
      }
    }

    // Shared entries
    const keptShares = [];
    const seenSharePkgs = new Set();
    for (const shareRaw of list(remote.shared)) {
      const share = isPlainObject(shareRaw) ? shareRaw : {};
      const pkg = share.package;
      const pkgLabel = typeof pkg === "string" && pkg ? pkg : "(invalid)";
      const reject = () => {
        rejected_share_entries += 1;
        violations.push(`share:${name}:${pkgLabel}:out_of_policy`);
      };
      if (!validPackage(pkg)) { reject(); continue; }
      if (seenSharePkgs.has(pkg)) { reject(); continue; }

      const requiredVersion = share.requiredVersion;
      const singleton = share.singleton === true;
      const strictVersion = share.strictVersion === true;
      const provided = share.providedVersion;

      if (typeof requiredVersion !== "string" || !rangeVersionPattern.test(requiredVersion)) {
        reject();
        continue;
      }
      if (isolatedName === null) {
        // public/default scope: strict singleton on host pin, no alternatives
        if (!singleton || !strictVersion) { reject(); continue; }
        const pin = hostPin.get(pkg);
        if (pin === undefined) { reject(); continue; }
        if (provided !== undefined && provided !== pin) { reject(); continue; }
        if (!satisfiesRange(requiredVersion, pin)) { reject(); continue; }
      } else {
        // isolated scope: own providedVersion, still strict singleton
        if (!singleton || !strictVersion) { reject(); continue; }
        if (!parseStable(provided)) { reject(); continue; }
        if (!satisfiesRange(requiredVersion, provided)) { reject(); continue; }
      }
      seenSharePkgs.add(pkg);
      keptShares.push(share);
    }
    if (remote.shared !== undefined) keptRemote.shared = keptShares;
    remotes.push(keptRemote);
  }

  const config = { ...input };
  config.hostShares = hostShares;
  config.remotes = remotes;
  return {
    ok: true,
    config,
    federation_violations: sortedUnique(violations),
    blocked_remotes,
    blocked_shares: rejected_share_entries + hostRejections,
    sanitized_mounts,
    removed_keys,
  };
}

/* ------------------------------------------------------------------ */
/* audit: filesystem helpers                                           */
/* ------------------------------------------------------------------ */

const STRONG_SRI = new Set(["sha384", "sha512"]);
const JS_EXT = /\.(?:js|mjs|cjs|jsx)$/;

/* Relative publish paths must stay inside publish/<owner>/ without traversal. */
function validPublishPath(rel, owner) {
  if (typeof rel !== "string" || rel === "") return false;
  if (rel.includes("\\")) return false;
  if (path.isAbsolute(rel)) return false;
  const parts = rel.split("/");
  if (parts.some(p => p === "" || p === "." || p === "..")) return false;
  const prefix = `publish/${owner}/`;
  if (!rel.startsWith(prefix)) return false;
  return true;
}

function collectFiles(root) {
  const files = new Set();
  const publish = path.join(root, "publish");
  const stat = fs.lstatSync(publish, { throwIfNoEntry: false });
  if (!stat?.isDirectory()) return files;
  const walk = (abs, relParts) => {
    for (const ent of fs.readdirSync(abs, { withFileTypes: true })) {
      if (ent.isSymbolicLink()) continue; // links never count as publish assets
      const childRel = [...relParts, ent.name];
      if (ent.isDirectory()) {
        walk(path.join(abs, ent.name), childRel);
      } else if (ent.isFile()) {
        files.add(childRel.join("/"));
      }
    }
  };
  walk(publish, ["publish"]);
  return files;
}

/* ------------------------------------------------------------------ */
/* audit: simple directed cycles                                       */
/* ------------------------------------------------------------------ */

/* Find every simple directed cycle using iterative Tarjan SCC plus DFS
   enumeration restricted to each strongly connected component. */
function findCycles(adj) {
  const allNodes = new Set();
  for (const [from, targets] of adj) {
    allNodes.add(from);
    for (const to of targets) allNodes.add(to);
  }
  const nodes = [...allNodes].sort();

  /* Iterative Tarjan: group nodes into strongly connected components. */
  const indexMap = new Map();
  const low = new Map();
  const onStackSet = new Set();
  const tarjanStack = [];
  const sccs = [];
  let counter = 0;

  for (const start of nodes) {
    if (indexMap.has(start)) continue;
    const work = [{ node: start, edgeIdx: 0 }];
    indexMap.set(start, counter);
    low.set(start, counter);
    counter += 1;
    tarjanStack.push(start);
    onStackSet.add(start);

    while (work.length) {
      const frame = work[work.length - 1];
      const neighbors = [...(adj.get(frame.node) || [])].sort();
      if (frame.edgeIdx < neighbors.length) {
        const next = neighbors[frame.edgeIdx++];
        if (!indexMap.has(next)) {
          indexMap.set(next, counter);
          low.set(next, counter);
          counter += 1;
          tarjanStack.push(next);
          onStackSet.add(next);
          work.push({ node: next, edgeIdx: 0 });
        } else if (onStackSet.has(next)) {
          low.set(frame.node, Math.min(low.get(frame.node), indexMap.get(next)));
        }
      } else {
        if (low.get(frame.node) === indexMap.get(frame.node)) {
          const component = [];
          let popped;
          do {
            popped = tarjanStack.pop();
            onStackSet.delete(popped);
            component.push(popped);
          } while (popped !== frame.node);
          sccs.push(component);
        }
        work.pop();
        if (work.length) {
          const parent = work[work.length - 1].node;
          low.set(parent, Math.min(low.get(parent), low.get(frame.node)));
        }
      }
    }
  }

  const cycles = new Set();
  const rotate = cycleNodes => {
    let minIdx = 0;
    for (let i = 1; i < cycleNodes.length; i++) {
      if (cycleNodes[i] < cycleNodes[minIdx]) minIdx = i;
    }
    return [...cycleNodes.slice(minIdx), ...cycleNodes.slice(0, minIdx), cycleNodes[minIdx]];
  };

  /* Enumerate simple cycles within each non-trivial SCC via bounded DFS.
     Self loops (a node pointing at itself) are single-node cycles. */
  for (const component of sccs) {
    const members = new Set(component);
    for (const node of component) {
      if (adj.get(node)?.has(node)) {
        cycles.add([node, node].join(" -> "));
      }
    }
    const sortedComponent = [...component].sort();
    for (const source of sortedComponent) {
      const path = [source];
      const onPath = new Set([source]);
      // iterative DFS: each frame tracks the next neighbor index to visit
      const stack = [{ node: source, neighbors: [...(adj.get(source) || [])].sort(), idx: 0 }];
      while (stack.length) {
        const frame = stack[stack.length - 1];
        if (frame.idx >= frame.neighbors.length) {
          onPath.delete(frame.node);
          path.pop();
          stack.pop();
          continue;
        }
        const next = frame.neighbors[frame.idx++];
        if (!members.has(next)) continue;
        if (next === source) {
          cycles.add(rotate([...path]).join(" -> "));
        } else if (!onPath.has(next) && next > source) {
          path.push(next);
          onPath.add(next);
          stack.push({ node: next, neighbors: [...(adj.get(next) || [])].sort(), idx: 0 });
        }
      }
    }
  }
  return [...cycles].sort().map(line => line.split(" -> "));
}

/* ------------------------------------------------------------------ */
/* audit: main release report                                          */
/* ------------------------------------------------------------------ */

function auditRelease(root) {
  const release = readJson(path.join(root, "federation-release.json"));
  const files = collectFiles(root);
  const broken_refs = [];
  const sri_failures = [];
  const registered = new Set();
  const adj = new Map();
  const addEdge = (from, to) => {
    if (!adj.has(from)) adj.set(from, new Set());
    adj.get(from).add(to);
  };
  const pushBroken = (entry, ref, reason) => broken_refs.push({ entry, ref, reason });
  const pushSri = (entry, file, reason) => sri_failures.push({ entry, file, reason });

  const checkSri = (entry, relPath, integrity, mustBeStrong) => {
    const abs = path.join(root, relPath);
    if (!fs.lstatSync(abs, { throwIfNoEntry: false })?.isFile()) return;
    const match = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/.exec(integrity ?? "");
    if (!match || (mustBeStrong && !STRONG_SRI.has(match[1]))) {
      pushSri(entry, relPath, "weak_or_missing_sri");
      return;
    }
    let expected;
    try {
      expected = Buffer.from(match[2], "base64").toString("base64");
    } catch {
      pushSri(entry, relPath, "weak_or_missing_sri");
      return;
    }
    if (expected !== match[2]) {
      pushSri(entry, relPath, "weak_or_missing_sri");
      return;
    }
    const actual = createHash(match[1]).update(fs.readFileSync(abs)).digest("base64");
    if (actual !== match[2]) pushSri(entry, relPath, "mismatch");
  };

  const knownNodes = new Set();
  for (const container of list(release.containers)) {
    if (!isPlainObject(container)) continue;
    const cname = typeof container.name === "string" ? container.name : "(invalid)";
    knownNodes.add(`${cname}#@entry`);
    for (const frag of list(container.fragments)) {
      if (isPlainObject(frag) && typeof frag.id === "string" && frag.id !== "") {
        knownNodes.add(`${cname}#${frag.id}`);
      }
    }
  }

  for (const container of list(release.containers)) {
    if (!isPlainObject(container)) continue;
    const name = typeof container.name === "string" ? container.name : "(invalid)";
    const entryNode = `${name}#@entry`;
    const entryPath = container.entry?.path;
    if (typeof entryPath !== "string" || !validPublishPath(entryPath, name)) {
      pushBroken(entryNode, typeof entryPath === "string" ? entryPath : "", "invalid_path");
      continue;
    }
    registered.add(entryPath);
    if (!files.has(entryPath)) {
      pushBroken(entryNode, entryPath, "missing_file");
    } else {
      checkSri(entryNode, entryPath, container.entry?.integrity, true);
    }

    const exposes = isPlainObject(container.exposes) ? container.exposes : {};
    const fragmentIds = new Set();
    for (const frag of list(container.fragments)) {
      if (!isPlainObject(frag)) continue;
      const id = frag.id;
      const fragNode = `${name}#${typeof id === "string" ? id : ""}`;
      if (typeof id !== "string" || id === "") {
        pushBroken(entryNode, "", "missing_key");
        continue;
      }
      if (fragmentIds.has(id)) {
        pushBroken(entryNode, id, "duplicate_key");
        continue;
      }
      const fragPath = frag.path;
      if (typeof fragPath !== "string" || !validPublishPath(fragPath, name)) {
        pushBroken(fragNode, typeof fragPath === "string" ? fragPath : "", "invalid_path");
        continue;
      }
      fragmentIds.add(id);
      registered.add(fragPath);
      if (!files.has(fragPath)) {
        pushBroken(fragNode, fragPath, "missing_file");
      } else {
        checkSri(fragNode, fragPath, frag.integrity, frag.critical === true);
      }
      for (const req of list(frag.requires)) {
        if (typeof req !== "string" || req === "" || !req.includes("#")) {
          pushBroken(fragNode, typeof req === "string" ? req : "", "missing_key");
          continue;
        }
        if (knownNodes.has(req)) addEdge(fragNode, req);
        else pushBroken(fragNode, req, "missing_key");
      }
    }

    for (const [key, fragId] of Object.entries(exposes)) {
      if (!/^\.\/[A-Za-z0-9._-]+$/.test(key) || typeof fragId !== "string" || fragId === "") {
        pushBroken(entryNode, key, "invalid_expose");
        continue;
      }
      const target = `${name}#${fragId}`;
      if (!fragmentIds.has(fragId)) {
        pushBroken(entryNode, target, "missing_key");
        continue;
      }
      addEdge(entryNode, target);
    }
  }

  const orphan_assets = [...files]
    .filter(file => !registered.has(file) && !file.endsWith(".map"))
    .sort();
  const import_cycles = findCycles(adj);
  const secret_findings = findSecrets(root, files);

  return {
    ok: true,
    orphan_assets,
    broken_refs: dedupeBroken(broken_refs),
    sri_failures: [...sri_failures].sort(compareSri),
    import_cycles,
    secret_findings,
  };
}

function dedupeBroken(items) {
  const seen = new Set();
  const out = [];
  for (const item of items) {
    const key = `${item.entry}\u0000${item.ref}\u0000${item.reason}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(item);
  }
  out.sort((a, b) => {
    for (const key of ["entry", "ref", "reason"]) {
      if (a[key] !== b[key]) return a[key] < b[key] ? -1 : 1;
    }
    return 0;
  });
  return out;
}
const compareSri = (a, b) => {
  for (const key of ["entry", "file", "reason"]) {
    if (a[key] !== b[key]) return a[key] < b[key] ? -1 : 1;
  }
  return 0;
};

/* ------------------------------------------------------------------ */
/* audit: source maps and secret mapping                               */
/* ------------------------------------------------------------------ */

const SECRET_PATTERNS = [
  ["aws", /(?:AKIA|ASIA)[0-9A-Z]{16}/g],
  ["github", /gh[pousr]_[A-Za-z0-9]{36,255}/g],
  ["stripe", /(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}/g],
  ["private_key", /-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----/g],
];

function findSecrets(root, files) {
  const findings = [];
  for (const rel of [...files].sort()) {
    if (!JS_EXT.test(rel)) continue;
    const abs = path.join(root, rel);
    let content;
    try {
      content = fs.readFileSync(abs, "utf8");
    } catch {
      continue;
    }
    const annotation = lastSourceMapAnnotation(content);
    if (!annotation) continue;
    const map = loadSourceMap(root, abs, annotation);
    if (!map) continue;
    collectMappedSecrets(rel, content, map, findings);
  }
  findings.sort((a, b) => {
    for (const key of ["gen_file", "gen_line", "gen_col", "kind", "orig_source", "orig_line"]) {
      if (a[key] !== b[key]) return a[key] < b[key] ? -1 : 1;
    }
    return 0;
  });
  return findings;
}

function lastSourceMapAnnotation(content) {
  const re = /\/\/[#@]\s*sourceMappingURL=([^\s*]+)\s*$/gm;
  let match;
  let last = null;
  while ((match = re.exec(content)) !== null) last = match[1];
  return last;
}

function loadSourceMap(root, genAbs, annotation) {
  try {
    if (annotation.startsWith("data:")) {
      const m = /^data:application\/json(?:;charset=[^;,]+)?(;base64)?,(.*)$/s.exec(annotation);
      if (!m) return null;
      const text = m[1]
        ? Buffer.from(m[2], "base64").toString("utf8")
        : decodeURIComponent(m[2]);
      return JSON.parse(text);
    }
    if (/^[a-z][a-z0-9+.-]*:/i.test(annotation) || annotation.startsWith("//")) return null;
    const target = path.resolve(path.dirname(genAbs), annotation);
    const rootResolved = path.resolve(root);
    if (target !== rootResolved && !target.startsWith(rootResolved + path.sep)) return null;
    if (fs.lstatSync(target, { throwIfNoEntry: false })?.isSymbolicLink?.()) return null;
    return JSON.parse(fs.readFileSync(target, "utf8"));
  } catch {
    return null;
  }
}

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function decodeVlq(segment) {
  const values = [];
  let shift = 0;
  let accumulated = 0;
  for (const ch of segment) {
    const digit = B64.indexOf(ch);
    if (digit < 0) return null;
    accumulated += (digit & 31) << shift;
    if (digit & 32) {
      shift += 5;
    } else {
      const negative = accumulated & 1;
      values.push(negative ? -(accumulated >> 1) : accumulated >> 1);
      accumulated = 0;
      shift = 0;
    }
  }
  return shift === 0 ? values : null;
}

function decodeMap(map) {
  if (Array.isArray(map.sections)) {
    const lines = [];
    const sources = [];
    const contents = [];
    for (const section of map.sections) {
      const nested = section?.map;
      if (!isPlainObject(nested)) continue;
      const decoded = decodeMap(nested);
      const base = sources.length;
      sources.push(...decoded.sources);
      contents.push(...decoded.contents);
      const lineOffset = Number(section.offset?.line ?? 0);
      const colOffset = Number(section.offset?.column ?? 0);
      for (let i = 0; i < decoded.lines.length; i++) {
        const targetLine = i + lineOffset;
        while (lines.length <= targetLine) lines.push([]);
        for (const point of decoded.lines[i]) {
          const shifted = { ...point };
          if (i === 0) shifted.genCol = point.genCol + colOffset;
          if (point.source !== undefined) shifted.source = point.source + base;
          lines[targetLine].push(shifted);
        }
      }
    }
    for (const line of lines) line.sort((a, b) => a.genCol - b.genCol);
    return { lines, sources, contents };
  }
  const linesOut = String(map.mappings ?? "").split(";").map(() => []);
  const lines = String(map.mappings ?? "").split(";");
  let source = 0, origLine = 0, origCol = 0;
  for (let line = 0; line < lines.length; line++) {
    let genCol = 0;
    if (lines[line] === "") continue;
    for (const segment of lines[line].split(",")) {
      if (segment === "") continue;
      const decoded = decodeVlq(segment);
      if (!decoded) continue;
      genCol += decoded[0];
      const point = { genLine: line + 1, genCol: genCol + 1 };
      if (decoded.length >= 4) {
        source += decoded[1];
        origLine += decoded[2];
        origCol += decoded[3];
        point.source = source;
        point.origLine = origLine + 1;
        point.origCol = origCol + 1;
      }
      linesOut[line].push(point);
    }
  }
  return {
    lines: linesOut,
    sources: resolveSources(map),
    contents: list(map.sourcesContent),
  };
}

function resolveSources(map) {
  const root = typeof map.sourceRoot === "string" && map.sourceRoot !== ""
    ? map.sourceRoot.replace(/\/?$/, "/")
    : "";
  return list(map.sources).map(src => (typeof src === "string" && root ? root + src : src));
}

function utf16Column(lineText, byteOffset) {
  let units = 0;
  let bytes = 0;
  for (const ch of lineText) {
    if (bytes >= byteOffset) break;
    const code = ch.codePointAt(0);
    bytes += code <= 0x7f ? 1 : code <= 0x7ff ? 2 : code <= 0xffff ? 3 : 4;
    units += ch.length;
  }
  return units + 1;
}

function secretPresent(text, kind) {
  for (const [k, pattern] of SECRET_PATTERNS) {
    if (k === kind) {
      pattern.lastIndex = 0;
      return pattern.test(text);
    }
  }
  return false;
}

/* Earliest mapping point at or before the generated column. */
function locateMapping(lineMappings, col1) {
  let chosen = null;
  for (const point of lineMappings) {
    if (point.genCol <= col1) chosen = point;
    else break;
  }
  return chosen;
}

function collectMappedSecrets(genFile, genContent, map, findings) {
  const decoded = decodeMap(map);
  const mappings = decoded.lines;
  const sources = decoded.sources;
  const sourceContents = decoded.contents;
  const genLines = genContent.split("\n");
  const found = new Map();

  for (let lineIdx = 0; lineIdx < genLines.length; lineIdx++) {
    const lineText = genLines[lineIdx];
    for (const [kind, pattern] of SECRET_PATTERNS) {
      pattern.lastIndex = 0;
      let match;
      while ((match = pattern.exec(lineText)) !== null) {
        const col1 = utf16Column(lineText, Buffer.byteLength(lineText.slice(0, match.index)));
        const point = locateMapping(mappings[lineIdx] || [], col1);
        if (!point || point.source === undefined) continue;
        const origSource = sources[point.source];
        if (typeof origSource !== "string" || origSource === "") continue;
        const original = sourceContents[point.source];
        if (typeof original !== "string" || !secretPresent(original, kind)) continue;
        const key = `${genFile}\u0000${origSource}\u0000${point.origLine}\u0000${kind}`;
        const candidate = {
          gen_file: genFile,
          gen_line: lineIdx + 1,
          gen_col: col1,
          orig_source: origSource,
          orig_line: point.origLine,
          kind,
        };
        const existing = found.get(key);
        if (!existing ||
          candidate.gen_line < existing.gen_line ||
          (candidate.gen_line === existing.gen_line && candidate.gen_col < existing.gen_col)) {
          found.set(key, candidate);
        }
      }
    }
  }
  for (const item of found.values()) findings.push(item);
}

/* ------------------------------------------------------------------ */
/* bench                                                               */
/* ------------------------------------------------------------------ */

const VLQ_CHARS = B64;
function encodeVlq(value) {
  let num = value < 0 ? ((-value) << 1) | 1 : value << 1;
  let out = "";
  do {
    let digit = num & 31;
    num >>>= 5;
    if (num > 0) digit |= 32;
    out += VLQ_CHARS[digit];
  } while (num > 0);
  return out;
}

/* Build a simple one-line, one-segment source map for bench fixtures. */
function inlineSourceMap(origSource, origBody, tokenIndex) {
  const mappings = [
    encodeVlq(tokenIndex), encodeVlq(0), encodeVlq(0), encodeVlq(0),
  ].join("");
  const map = {
    version: 3,
    sources: [origSource],
    sourcesContent: [origBody],
    mappings,
  };
  return "data:application/json;base64," + Buffer.from(JSON.stringify(map)).toString("base64");
}

function bench() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "mfshield-bench-"));
  try {
    const containers = [];
    for (let i = 0; i < 208; i++) {
      const name = `remote${i}`;
      const folder = `publish/${name}`;
      fs.mkdirSync(path.join(root, folder), { recursive: true });

      const entryRel = `${folder}/remoteEntry.js`;
      const entryBody = `// ${name} entry\nexport const mount = 1;\n`;
      fs.writeFileSync(path.join(root, entryRel), entryBody);

      const fragRel = `${folder}/view.mjs`;
      const token = i % 4 === 0
        ? `AKIA${"A".repeat(16)}`
        : i % 4 === 1
          ? "ghp_" + "a".repeat(40)
          : i % 4 === 2
            ? "sk_live_" + "b".repeat(24)
            : "-----BEGIN PRIVATE KEY-----";
      const origBody = `export const token = "${token}";\n`;
      const fragPrefix = "const t=\"";
      const mapAnnotation = inlineSourceMap(`webpack:///${name}/view.js`, origBody, fragPrefix.length);
      const fragBody = `${fragPrefix}${token}";\n//# sourceMappingURL=${mapAnnotation}\n`;
      fs.writeFileSync(path.join(root, fragRel), fragBody);

      const entryIntegrity = "sha384-" + createHash("sha384").update(entryBody).digest("base64");
      const fragIntegrity = i === 5
        ? "sha256-" + createHash("sha256").update(fragBody).digest("base64")
        : "sha384-" + createHash("sha384").update(fragBody).digest("base64");

      const container = {
        name,
        entry: { path: entryRel, integrity: entryIntegrity },
        exposes: { "./View": "view" },
        fragments: [{
          id: "view",
          path: fragRel,
          integrity: fragIntegrity,
          critical: true,
          requires: [],
        }],
      };
      // forward dependency edges form one large ring across all containers
      container.fragments[0].requires.push(`remote${(i + 1) % 208}#view`);
      containers.push(container);
    }
    // one unregistered, un-mapped leftover file
    fs.writeFileSync(path.join(root, "publish/remote0/leftover.mjs"), "export const x = 1;\n");
    fs.writeFileSync(
      path.join(root, "federation-release.json"),
      JSON.stringify({ containers }),
    );

    const hostShares = [{ package: "react", version: "18.3.1" }];
    const remotes = Array.from({ length: 2880 }, (_, i) => ({
      name: `remote${i}`,
      remoteEntry: `https://cdn.example.test/app/${i}/remoteEntry.js`,
      shareScope: "default",
      mountKey: `mount${i}`,
      mountMarkup: `<p>Remote ${i}</p>`,
      mountStyles: "color: #000000; text-align: center",
      shared: [{
        package: "react",
        requiredVersion: "18.3.1",
        singleton: true,
        strictVersion: true,
      }],
    }));

    const start = performance.now();
    const retained = cleanConfig({ hostShares, remotes }).config.remotes.length;
    const reports = [auditRelease(root), auditRelease(root)];
    const elapsed = (performance.now() - start) / 1000;
    const audited = reports.length * 416;
    const findings = reports.reduce((sum, report) => sum + report.secret_findings.length, 0);
    return { ok: true, elapsed_sec: elapsed, retained, audited, findings };
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

const isMainProcess = process.argv[1] &&
  path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
const [, , command, argument] = process.argv;
if (isMainProcess) {
  if (command === "clean" && argument) {
    console.log(JSON.stringify(cleanConfig(readJson(argument))));
  } else if (command === "audit" && argument) {
    console.log(JSON.stringify(auditRelease(argument)));
  } else if (command === "bench" && !argument) {
    console.log(JSON.stringify(bench()));
  } else {
    console.error("usage: node mfshield.mjs <clean|audit|bench> [path]");
    process.exitCode = 2;
  }
}

export { cleanConfig, auditRelease, bench as benchPublic };
