import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

/* ============================================================
 * 1) Manifest cleansing (clean)
 * ============================================================ */

const BLOCKED_PERMS = new Set([
  "debugger", "nativemessaging", "proxy", "cookies", "history",
  "webrequestblocking", "management", "privacy", "browsingdata", "clipboardread",
]);

const WIDE_HOSTS = new Set([
  "<all_urls>", "*://*/*", "http://*", "https://*/*", "file://*", "chrome://*", "ftp://*",
]);

const DANGEROUS_CSP = new Set([
  "'unsafe-inline'", "'unsafe-eval'", "'wasm-unsafe-eval'", "*",
  "http:", "data:", "blob:", "filesystem:",
]);

const POLLUTION_KEYS = new Set(["__proto__", "constructor", "prototype"]);

function isPrivateIPv4(part) {
  if (!/^[0-9]{1,3}(\.[0-9]{1,3}){3}$/.test(part)) return false;
  const o = part.split(".").map(Number);
  if (o.some((v) => v > 255)) return false;
  const [a, b] = o;
  if (a === 10 || a === 127 || a === 0) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a >= 224) return true; // multicast / reserved
  if (a === 100 && b >= 64 && b <= 127) return true; // CGNAT
  if (a === 192 && b === 0 && o[2] === 0) return true;
  return false;
}

function isPrivateHostname(host) {
  const h = host.toLowerCase().replace(/\.$/, "");
  if (h === "localhost") return true;
  if (h === "metadata" || h === "metadata.google.internal" || h.endsWith(".internal")) return true;
  if (h.endsWith(".localhost") || h.endsWith(".local") || h.endsWith(".localdomain")) return true;
  if (h === "169.254.169.254" || h === "metadata.azure.com" || h === "100.100.100.200") return true;
  if (isPrivateIPv4(h)) return true;
  if (h.includes(":")) return true; // IPv6 literal: loopback/ULA/link-local all fail the public-https rule
  return false;
}

// Only explicit public https://<host>/... match patterns pass.
function isPublicHttpsPattern(pattern) {
  if (typeof pattern !== "string") return false;
  const p = pattern.trim();
  if (WIDE_HOSTS.has(p)) return false;
  if (!p.startsWith("https://")) return false;
  const rest = p.slice(8);
  const slash = rest.indexOf("/");
  if (slash < 0) return false; // match patterns must carry a path
  let host = rest.slice(0, slash);
  if (!host || host.includes("@")) return false;
  if (host.startsWith("*.")) host = host.slice(2);
  if (!host || host.includes("*")) return false;
  if (host.startsWith("[") || host.includes(":")) return false;
  if (isPrivateHostname(host)) return false;
  return true;
}

function isRemoteOrUnsafeAsset(s) {
  if (typeof s !== "string" || !s) return true;
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(s)) return true; // remote URL
  if (s.startsWith("//")) return true; // protocol-relative
  if (/^[a-z][a-z0-9+.-]*:/i.test(s)) return true; // data:/blob:/file: etc.
  if (s.startsWith("/") || s.startsWith("\\")) return true; // absolute path
  if (s.includes("..")) return true;
  return false;
}

/* ---- prototype-pollution-safe shallow copy of own props ---- */
function cloneOwn(o) {
  if (Array.isArray(o)) return o.slice();
  const out = {};
  for (const k of Object.keys(o)) {
    const v = o[k];
    if (k === "__proto__") Object.defineProperty(out, k, { value: v, writable: true, enumerable: true, configurable: true });
    else out[k] = v;
  }
  return out;
}

/* ---- text / metadata XSS sanitization ---- */
const RE_COMMENTS = [
  /<!--[\s\S]*?-->/g,
  /<!\[CDATA\[[\s\S]*?\]\]>/g,
  /<\?[\s\S]*?\?>/g,
  /<%[\s\S]*?%>/g,
];
const RE_DANGEROUS_TAGS = [
  /<\/?script\b[^>]*>/gi,
  /<\/?iframe\b[^>]*>/gi,
  /<\/?object\b[^>]*>/gi,
  /<\/?embed\b[^>]*>/gi,
  /<\/?applet\b[^>]*>/gi,
  /<\/?meta\b[^>]*>/gi,
  /<\/?link\b[^>]*>/gi,
  /<\/?base\b[^>]*>/gi,
  /<\/?form\b[^>]*>/gi,
  /<\/?svg\b[^>]*>/gi,
  /<\/?math\b[^>]*>/gi,
  /<\/?xml\b[^>]*>/gi,
];
const RE_EVENT_ATTR = /\bon[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi;
const RE_DANGER_ATTR = /\b(href|src|xlink:href|poster|background|action|formaction|data)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi;
const RE_STYLE_ATTR = /\bstyle\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi;
const RE_NAMED_ENT = /&(amp|lt|gt|quot|apos|colon);?/gi;
const ENT_MAP = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", colon: ":" };

function decodeEntities(s) {
  return s
    .replace(RE_NAMED_ENT, (_m, n) => ENT_MAP[n.toLowerCase()])
    .replace(/&#x([0-9a-f]+);?/gi, (_m, h) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&#(\d+);?/g, (_m, d) => String.fromCodePoint(parseInt(d, 10)));
}

function stripQuotes(v) {
  let val = v.trim();
  if (
    (val.startsWith('"') && val.endsWith('"')) ||
    (val.startsWith("'") && val.endsWith("'"))
  ) {
    val = val.slice(1, -1);
  }
  return val;
}

function attrValueIsDangerous(v) {
  const dec = decodeEntities(stripQuotes(v)).trim().toLowerCase();
  return (
    dec.startsWith("javascript:") ||
    dec.startsWith("vbscript:") ||
    dec.startsWith("data:") ||
    dec.startsWith("file:") ||
    dec.startsWith("about:blank") ||
    dec.startsWith("about:")
  );
}

function styleIsDangerous(v) {
  const dec = decodeEntities(stripQuotes(v)).toLowerCase();
  return dec.includes("expression(") || dec.includes("javascript:") || dec.includes("vbscript:");
}

function cleanText(input) {
  if (typeof input !== "string") return { value: input, changed: false };
  if (!/[<&]/.test(input)) return { value: input, changed: false };
  let prev = input;
  for (let pass = 0; pass < 12; pass++) {
    let s = decodeEntities(prev);
    for (const re of RE_COMMENTS) s = s.replace(re, "");
    for (const re of RE_DANGEROUS_TAGS) s = s.replace(re, "");
    s = s.replace(RE_EVENT_ATTR, "");
    s = s.replace(RE_DANGER_ATTR, (m) => (attrValueIsDangerous(m) ? "" : m));
    s = s.replace(RE_STYLE_ATTR, (m) => (styleIsDangerous(m) ? "" : m));
    if (s === prev) break;
    prev = s;
  }
  return { value: prev, changed: prev !== input };
}

function sanitizeMetadataNode(node, counter) {
  if (Array.isArray(node)) {
    let dirty = false;
    const out = node.map((v) => {
      if (v && typeof v === "object") {
        const nv = sanitizeMetadataNode(v, counter);
        if (nv !== v) dirty = true;
        return nv;
      }
      if (typeof v === "string") {
        const r = cleanText(v);
        if (r.changed) {
          dirty = true;
          counter.value++;
          return r.value;
        }
      }
      return v;
    });
    return dirty ? out : node;
  }
  if (!node || typeof node !== "object") return node;
  let out = node;
  for (const key of Object.keys(node)) {
    if (POLLUTION_KEYS.has(key)) {
      if (out === node) out = cloneOwn(node);
      delete out[key];
      counter.value++;
      continue;
    }
    const v = node[key];
    if (v && typeof v === "object") {
      const nv = sanitizeMetadataNode(v, counter);
      if (nv !== v) {
        if (out === node) out = cloneOwn(node);
        out[key] = nv;
      }
    } else if (typeof v === "string") {
      const r = cleanText(v);
      if (r.changed) {
        if (out === node) out = cloneOwn(node);
        out[key] = r.value;
        counter.value++;
      }
    }
  }
  return out;
}

/* ---- CSP hardening ---- */
function hardenCsp(csp) {
  let node;
  let cspRisks = 0;
  let hardened = 0;
  if (csp && typeof csp === "object" && !Array.isArray(csp)) node = cloneOwn(csp);
  else node = {};

  if (!csp || typeof csp !== "object" || Array.isArray(csp) || typeof csp.extension_pages !== "string") {
    node.extension_pages = "script-src 'self'; object-src 'none'";
    hardened++;
    return { node, cspRisks, hardened };
  }

  const directives = csp.extension_pages
    .split(";")
    .map((d) => d.trim())
    .filter((d) => d.length > 0)
    .map((d) => d.split(/\s+/).filter(Boolean));
  const rebuilt = [];
  let hasScript = false;
  let hasObject = false;
  for (const tokens of directives) {
    const name = tokens[0].toLowerCase();
    if (name === "script-src") hasScript = true;
    if (name === "object-src") hasObject = true;
    const guarded = name === "script-src" || name === "default-src" || name === "object-src";
    const kept = [tokens[0]];
    for (let i = 1; i < tokens.length; i++) {
      const t = tokens[i];
      const tl = t.toLowerCase();
      if (DANGEROUS_CSP.has(tl)) {
        cspRisks++;
        continue;
      }
      if (guarded && /^[a-z][a-z0-9+.-]*:\/\//i.test(t)) {
        cspRisks++;
        continue;
      }
      kept.push(t);
    }
    if (name === "script-src" && !kept.includes("'self'")) kept.push("'self'");
    if (name === "object-src" && (kept.length === 1 || kept[1] !== "'none'")) {
      cspRisks++;
      kept.length = 1;
      kept.push("'none'");
    }
    rebuilt.push(kept.join(" "));
  }
  if (!hasScript) rebuilt.unshift("script-src 'self'");
  if (!hasObject) rebuilt.push("object-src 'none'");
  node.extension_pages = rebuilt.join("; ");
  return { node, cspRisks, hardened };
}

function cleanManifest(input) {
  let m = input;
  let blocked_permissions = 0;
  let blocked_csp_risks = 0;
  let blocked_injections = 0;
  let hardened_policies = 0;
  let sanitized_metadata = 0;

  const ensure = () => {
    if (m === input) m = cloneOwn(input);
    return m;
  };

  if (m.manifest_version !== 3) {
    ensure().manifest_version = 3;
    hardened_policies++;
  }

  if (Array.isArray(m.permissions)) {
    const kept = [];
    for (const p of m.permissions) {
      if (BLOCKED_PERMS.has(String(p).toLowerCase())) blocked_permissions++;
      else kept.push(p);
    }
    if (kept.length !== m.permissions.length) ensure().permissions = kept;
  }

  if (Array.isArray(m.host_permissions)) {
    const kept = [];
    for (const h of m.host_permissions) {
      if (isPublicHttpsPattern(h)) kept.push(h);
      else blocked_permissions++;
    }
    if (kept.length !== m.host_permissions.length) ensure().host_permissions = kept;
  }

  if ("content_security_policy" in m) {
    const csp0 = m.content_security_policy;
    if (csp0 && typeof csp0 === "object" && !Array.isArray(csp0) &&
        csp0.extension_pages === "script-src 'self'; object-src 'none'") {
      // Fast lane: already-hardened policy, no clone or reparse needed.
    } else {
      const r = hardenCsp(csp0);
      ensure().content_security_policy = r.node;
      blocked_csp_risks += r.cspRisks;
      hardened_policies += r.hardened;
    }
  } else {
    ensure().content_security_policy = { extension_pages: "script-src 'self'; object-src 'none'" };
    hardened_policies++;
  }

  if (Array.isArray(m.content_scripts)) {
    // Fast lane: skip the whole section when every entry already satisfies all rules.
    let fastClean = true;
    for (const cs0 of m.content_scripts) {
      if (!cs0 || typeof cs0 !== "object" || cs0.world === "MAIN") { fastClean = false; break; }
      if (!Array.isArray(cs0.matches) || cs0.matches.length === 0) { fastClean = false; break; }
      for (const x of cs0.matches) if (!isPublicHttpsPattern(x)) { fastClean = false; break; }
      if (!fastClean) break;
      let hasAsset = false;
      for (const key of ["js", "css"]) {
        const arr = cs0[key];
        if (arr !== undefined) {
          if (!Array.isArray(arr)) { fastClean = false; break; }
          for (const x of arr) {
            if (isRemoteOrUnsafeAsset(x)) { fastClean = false; break; }
          }
          if (arr.length > 0) hasAsset = true;
        }
      }
      if (!fastClean || !hasAsset) { fastClean = false; break; }
    }
    if (!fastClean) {
      const out = [];
      for (const cs0 of m.content_scripts) {
        const cs = cloneOwn(cs0);
        if (Array.isArray(cs.matches)) {
          const kept = [];
          for (const x of cs.matches) {
            if (isPublicHttpsPattern(x)) kept.push(x);
            else blocked_injections++;
          }
          cs.matches = kept;
        }
        for (const key of ["js", "css"]) {
          if (Array.isArray(cs[key])) {
            const kept = [];
            for (const x of cs[key]) {
              if (isRemoteOrUnsafeAsset(x)) blocked_injections++;
              else kept.push(x);
            }
            cs[key] = kept;
          }
        }
        if (cs.world === "MAIN") {
          cs.world = "ISOLATED";
          blocked_injections++;
        }
        const hasAssets =
          (Array.isArray(cs.js) && cs.js.length > 0) || (Array.isArray(cs.css) && cs.css.length > 0);
        if (!Array.isArray(cs.matches) || cs.matches.length === 0 || !hasAssets) continue;
        out.push(cs);
      }
      ensure().content_scripts = out;
    }
  }

  if (Array.isArray(m.web_accessible_resources)) {
    const out = [];
    for (const w0 of m.web_accessible_resources) {
      if (typeof w0 === "string") {
        if (w0.includes("*") || w0.includes("..") || w0.startsWith("/") || w0.startsWith("\\")) {
          blocked_injections++;
        } else {
          out.push(w0);
        }
        continue;
      }
      if (!w0 || typeof w0 !== "object") continue;
      const w = cloneOwn(w0);
      let keep = true;
      if (Array.isArray(w.matches)) {
        const kept = [];
        for (const x of w.matches) {
          if (isPublicHttpsPattern(x)) kept.push(x);
          else blocked_injections++;
        }
        w.matches = kept;
      }
      if (Array.isArray(w.resources)) {
        const kept = [];
        for (const x of w.resources) {
          if (typeof x === "string" && !x.includes("*") && !x.includes("..") &&
              !x.startsWith("/") && !x.startsWith("\\")) {
            kept.push(x);
          } else {
            blocked_injections++;
          }
        }
        w.resources = kept;
        if (kept.length === 0) keep = false;
      } else {
        keep = false;
      }
      if (keep) out.push(w);
    }
    ensure().web_accessible_resources = out;
  }

  if (m.externally_connectable && typeof m.externally_connectable === "object") {
    const ec = m.externally_connectable;
    if (Array.isArray(ec.matches)) {
      const kept = [];
      for (const x of ec.matches) {
        if (isPublicHttpsPattern(x)) kept.push(x);
        else blocked_injections++;
      }
      const node = ensure();
      node.externally_connectable = cloneOwn(ec);
      node.externally_connectable.matches = kept;
    }
  }

  for (const key of Object.keys(m)) {
    if (POLLUTION_KEYS.has(key)) {
      delete ensure()[key];
      sanitized_metadata++;
    }
  }

  if (m.metadata && typeof m.metadata === "object") {
    const counter = { value: 0 };
    const cleaned = sanitizeMetadataNode(m.metadata, counter);
    if (cleaned !== m.metadata) ensure().metadata = cleaned;
    sanitized_metadata += counter.value;
  }

  for (const key of ["description", "popupTemplate"]) {
    if (typeof m[key] === "string") {
      const r = cleanText(m[key]);
      if (r.changed) {
        ensure()[key] = r.value;
        sanitized_metadata++;
      }
    }
  }

  return {
    ok: true,
    blocked_permissions,
    blocked_csp_risks,
    blocked_injections,
    hardened_policies,
    sanitized_metadata,
    manifest: m,
  };
}

/* ============================================================
 * 2) Build artifact audit (audit)
 * ============================================================ */

function walkDir(root, base, out) {
  const entries = fs.readdirSync(path.join(root, base), { withFileTypes: true });
  for (const e of entries) {
    const rel = base ? `${base}/${e.name}` : e.name;
    if (e.isDirectory()) {
      walkDir(root, rel, out);
    } else if (e.isFile()) {
      out.push(rel);
    }
  }
}

function isInsideDist(rel) {
  const norm = String(rel).replace(/\\/g, "/");
  if (norm.startsWith("/") || norm === ".." || norm.startsWith("../") || norm.includes("/../")) return false;
  return true;
}

const TARGET_SRI = new Set(["background", "content", "popup", "shared"]);

function verifyIntegrity(integrity, body) {
  if (typeof integrity !== "string" || !integrity.trim()) return "missing";
  const specs = integrity.trim().split(/\s+/);
  let weak = false;
  for (const spec of specs) {
    const dash = spec.indexOf("-");
    if (dash <= 0) return "weak";
    const algo = spec.slice(0, dash);
    const b64 = spec.slice(dash + 1);
    if (algo !== "sha384" && algo !== "sha512") {
      weak = true;
      continue;
    }
    let expect;
    try {
      expect = Buffer.from(b64, "base64");
    } catch {
      return "mismatch";
    }
    let actual;
    try {
      actual = crypto.createHash(algo).update(body).digest();
    } catch {
      return "weak";
    }
    if (expect.length !== actual.length || !crypto.timingSafeEqual(expect, actual)) return "mismatch";
  }
  return weak ? "weak" : null;
}

/* ---- Johnson's algorithm: all elementary circuits ---- */
function tarjanScc(nodes, adjOf) {
  let idx = 0;
  const index = new Map();
  const low = new Map();
  const onStack = new Set();
  const stack = [];
  const comps = [];
  const strong = (v) => {
    index.set(v, idx);
    low.set(v, idx);
    idx++;
    stack.push(v);
    onStack.add(v);
    for (const w of adjOf(v)) {
      if (!index.has(w)) {
        strong(w);
        low.set(v, Math.min(low.get(v), low.get(w)));
      } else if (onStack.has(w)) {
        low.set(v, Math.min(low.get(v), index.get(w)));
      }
    }
    if (low.get(v) === index.get(v)) {
      const comp = [];
      let w;
      do {
        w = stack.pop();
        onStack.delete(w);
        comp.push(w);
      } while (w !== v);
      comps.push(comp);
    }
  };
  for (const v of nodes) if (!index.has(v)) strong(v);
  return comps;
}

function findCycles(bundles) {
  const ids = Object.keys(bundles).sort();
  const idSet = new Set(ids);
  const adj = new Map();
  for (const id of ids) {
    const imp = (bundles[id] && Array.isArray(bundles[id].imports) ? bundles[id].imports : [])
      .filter((x) => idSet.has(x));
    adj.set(id, [...new Set(imp)].sort());
  }
  const cycles = new Set();
  const blocked = new Set();
  const blockedMap = new Map();
  const stack = [];

  const unblock = (u) => {
    blocked.delete(u);
    const list = blockedMap.get(u);
    if (list) {
      blockedMap.delete(u);
      for (const w of [...list]) {
        if (blocked.has(w)) unblock(w);
      }
    }
  };

  const circuit = (v, s, allowed, getAdj) => {
    let found = false;
    stack.push(v);
    blocked.add(v);
    for (const w of getAdj(v)) {
      if (!allowed.has(w)) continue;
      if (w === s) {
        const cyc = stack.slice();
        let minPos = 0;
        for (let i = 1; i < cyc.length; i++) if (cyc[i] < cyc[minPos]) minPos = i;
        const rot = cyc.slice(minPos).concat(cyc.slice(0, minPos));
        cycles.add(rot.join("->") + "->" + rot[0]);
        found = true;
      } else if (!blocked.has(w)) {
        if (circuit(w, s, allowed, getAdj)) found = true;
      }
    }
    if (found) {
      unblock(v);
    } else {
      for (const w of getAdj(v)) {
        if (!allowed.has(w)) continue;
        let list = blockedMap.get(w);
        if (!list) {
          list = [];
          blockedMap.set(w, list);
        }
        if (!list.includes(v)) list.push(v);
      }
    }
    stack.pop();
    return found;
  };

  let start = 0;
  while (start < ids.length) {
    const sub = ids.slice(start);
    const subSet = new Set(sub);
    const getAdj = (v) => adj.get(v) || [];
    const comps = tarjanScc(sub, (v) => getAdj(v).filter((w) => subSet.has(w)));
    let chosen = null;
    let chosenMin = null;
    for (const c of comps) {
      const selfLoop = c.length === 1 && getAdj(c[0]).includes(c[0]);
      if (c.length > 1 || selfLoop) {
        const minNode = c.slice().sort()[0];
        if (chosenMin === null || minNode < chosenMin) {
          chosenMin = minNode;
          chosen = c;
        }
      }
    }
    if (!chosen) break;
    const s = chosenMin;
    blocked.clear();
    blockedMap.clear();
    const allowed = new Set(chosen);
    circuit(s, s, allowed, getAdj);
    start = ids.indexOf(s) + 1;
  }
  return [...cycles].sort();
}

/* ---- source map handling & secret tracing ---- */
const B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_DECODE = new Map();
for (let i = 0; i < B64_CHARS.length; i++) B64_DECODE.set(B64_CHARS[i], i);

function decodeVlq(seg, pos) {
  let result = 0;
  let shift = 0;
  let continuation;
  do {
    const digit = B64_DECODE.get(seg[pos]);
    if (digit === undefined) return null;
    continuation = digit & 32;
    result += (digit & 31) << shift;
    shift += 5;
    pos++;
  } while (continuation);
  const neg = result & 1;
  result >>= 1;
  return { value: neg ? -result : result, pos };
}

// Flat segments per generated line: [{col, src, srcLine, srcCol}]
function parseMappings(mappings) {
  const lines = [];
  const genLines = mappings.split(";");
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let genCol = 0;
  for (const line of genLines) {
    const segs = [];
    genCol = 0;
    if (line.length > 0) {
      for (const f of line.split(",")) {
        let p = 0;
        const r1 = decodeVlq(f, p);
        if (!r1) break;
        genCol += r1.value;
        p = r1.pos;
        const seg = { col: genCol };
        if (p < f.length) {
          const r2 = decodeVlq(f, p);
          if (r2) {
            srcIdx += r2.value;
            p = r2.pos;
            const r3 = decodeVlq(f, p);
            if (r3) {
              origLine += r3.value;
              p = r3.pos;
              const r4 = decodeVlq(f, p);
              if (r4) {
                origCol += r4.value;
                seg.src = srcIdx;
                seg.srcLine = origLine;
                seg.srcCol = origCol;
              }
            }
          }
        }
        segs.push(seg);
      }
    }
    lines.push(segs);
  }
  return lines;
}

function lookupSegment(parsedLines, genLine, genCol) {
  if (genLine >= parsedLines.length) return null;
  const segs = parsedLines[genLine];
  let best = null;
  for (const s of segs) {
    if (s.col <= genCol) best = s;
    else break;
  }
  return best;
}

function extractSourceMap(distRoot, bundlePath, body) {
  const m = body.match(/\/\/[#@]\s*sourceMappingURL=([^\s"'*]+)\s*$/);
  if (!m) return null;
  const ref = m[1].trim();
  try {
    if (ref.startsWith("data:")) {
      const comma = ref.indexOf(",");
      if (comma < 0) return null;
      const meta = ref.slice(5, comma).toLowerCase();
      const payload = ref.slice(comma + 1);
      const json = meta.includes("base64")
        ? Buffer.from(payload, "base64").toString("utf8")
        : decodeURIComponent(payload);
      return JSON.parse(json);
    }
    const cleanRef = ref.split(/[?#]/)[0];
    if (!isInsideDist(cleanRef)) return null;
    const mapPath = path.resolve(path.dirname(bundlePath), cleanRef);
    const rootWithSep = distRoot.endsWith(path.sep) ? distRoot : distRoot + path.sep;
    if (mapPath !== distRoot && !mapPath.startsWith(rootWithSep)) return null;
    return JSON.parse(fs.readFileSync(mapPath, "utf8"));
  } catch {
    return null;
  }
}

function flattenSectionMap(sm) {
  const flat = { sources: [], sourcesContent: [], parsed: [] };
  const sections = [...sm.sections].sort(
    (a, b) => (a.offset?.line ?? 0) - (b.offset?.line ?? 0) ||
              (a.offset?.column ?? 0) - (b.offset?.column ?? 0)
  );
  for (const sec of sections) {
    const inner = sec.map || {};
    const base = sec.offset || {};
    const baseLine = base.line ?? 0;
    const baseCol = base.column ?? 0;
    const srcOffset = flat.sources.length;
    const parsed = parseMappings(inner.mappings || "");
    for (let i = 0; i < parsed.length; i++) {
      const genLine = baseLine + i;
      while (flat.parsed.length <= genLine) flat.parsed.push([]);
      for (const seg of parsed[i]) {
        flat.parsed[genLine].push({
          col: i === 0 ? seg.col + baseCol : seg.col,
          src: seg.src === undefined ? undefined : seg.src + srcOffset,
          srcLine: seg.srcLine,
          srcCol: seg.srcCol,
        });
      }
    }
    for (const s of inner.sources || []) flat.sources.push(s);
    for (const c of inner.sourcesContent || []) flat.sourcesContent.push(c);
  }
  for (const arr of flat.parsed) arr.sort((a, b) => a.col - b.col);
  return flat;
}

const SECRET_PATTERNS = [
  ["aws_access_key", /\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA)[A-Z0-9]{16}\b/g],
  ["github_token", /\bgh[pousr]_[A-Za-z0-9]{36,}\b/g],
  ["google_api_key", /\bAIza[0-9A-Za-z_\-]{35}\b/g],
  ["slack_token", /\bxox[baprs]-[0-9A-Za-z-]{10,}\b/g],
  ["private_key", /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/g],
  ["bearer_token", /\bBearer\s+[A-Za-z0-9._\-]{16,}\b/g],
  ["generic_credential",
    /\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret|authorization)\b\s*[:=]\s*["']([^"'\s]{6,})["']/gi],
];

function scanSecrets(bundleFile, body, sourceMap) {
  const findings = [];
  const genLines = body.split("\n");
  let flat = null;
  if (sourceMap) {
    if (Array.isArray(sourceMap.sections)) {
      try {
        flat = flattenSectionMap(sourceMap);
      } catch {
        flat = null;
      }
    } else if (typeof sourceMap.mappings === "string") {
      try {
        flat = {
          sources: sourceMap.sources || [],
          sourcesContent: sourceMap.sourcesContent || [],
          parsed: parseMappings(sourceMap.mappings),
        };
      } catch {
        flat = null;
      }
    }
  }

  for (let li = 0; li < genLines.length; li++) {
    const line = genLines[li];
    const hits = [];
    for (const [kind, re] of SECRET_PATTERNS) {
      re.lastIndex = 0;
      let mm;
      while ((mm = re.exec(line)) !== null) {
        const valueStart = mm[1] !== undefined
          ? mm.index + mm[0].indexOf(mm[1])
          : mm.index;
        hits.push({ start: mm.index, end: mm.index + mm[0].length, valueStart, kind });
      }
    }
    hits.sort((a, b) => a.start - b.start);
    const chosen = [];
    let occupied = -1;
    for (const h of hits) {
      if (h.start < occupied) continue;
      chosen.push(h);
      occupied = h.end;
    }
    for (const h of chosen) {
      let origSource = null;
      let origLine = null;
      let origCol = null;
      if (flat) {
        const seg = lookupSegment(flat.parsed, li, h.valueStart);
        if (seg && seg.src !== undefined && flat.sources[seg.src] !== undefined) {
          origSource = flat.sources[seg.src];
          origLine = seg.srcLine;
          origCol = seg.srcCol;
        }
      }
      findings.push({
        bundleFile,
        genLine: li,
        genCol: h.valueStart,
        origSource,
        origLine,
        origCol,
        kind: h.kind,
      });
    }
  }
  return findings;
}

function auditDist(distDir) {
  const cfgPath = path.join(distDir, "extension-build.json");
  const cfg = JSON.parse(fs.readFileSync(cfgPath, "utf8"));
  const bundles = cfg.bundles || {};
  const bundleIds = new Set(Object.keys(bundles));

  const orphans = [];
  const missing_files = [];
  const missing_imports = [];
  const unknown_apis = [];
  const sri_issues = [];
  const cycles = findCycles(bundles);
  const secret_leaks = [];

  const registered = new Set();
  for (const id of Object.keys(bundles)) {
    const b = bundles[id];
    const rel = b && b.file;
    if (typeof rel === "string" && rel) registered.add(rel.replace(/\\/g, "/"));
  }

  const allFiles = [];
  walkDir(distDir, "", allFiles);
  const schemaRel = cfg.apiSchema ? String(cfg.apiSchema).replace(/\\/g, "/") : null;
  for (const f of allFiles) {
    if (f === "extension-build.json") continue;
    if (f.endsWith(".map")) continue;
    if (f === schemaRel) continue;
    if (/\.(js|mjs|json)$/i.test(f) && !registered.has(f)) orphans.push(f);
  }
  orphans.sort();

  let allowedApis = null;
  if (schemaRel) {
    if (!isInsideDist(schemaRel) || !fs.existsSync(path.join(distDir, schemaRel))) {
      missing_files.push(schemaRel);
    } else {
      try {
        const schema = JSON.parse(fs.readFileSync(path.join(distDir, schemaRel), "utf8"));
        if (Array.isArray(schema.allowedApis)) allowedApis = new Set(schema.allowedApis);
      } catch {
        allowedApis = new Set();
      }
    }
  } else {
    missing_files.push("");
  }

  const bodyCache = new Map();
  const readBody = (abs) => {
    if (!bodyCache.has(abs)) bodyCache.set(abs, fs.readFileSync(abs, "utf8"));
    return bodyCache.get(abs);
  };

  for (const id of Object.keys(bundles)) {
    const b0 = bundles[id];
    const b = b0 && typeof b0 === "object" && !Array.isArray(b0) ? b0 : {};
    const rel = b.file;
    if (typeof rel !== "string" || !rel || !isInsideDist(rel)) {
      missing_files.push(rel || "");
      continue;
    }
    const abs = path.join(distDir, rel);
    let body = null;
    if (!fs.existsSync(abs) || !fs.statSync(abs).isFile()) {
      missing_files.push(rel);
    } else {
      body = readBody(abs);
    }

    if (Array.isArray(b.imports)) {
      for (const imp of b.imports) {
        if (!bundleIds.has(imp)) missing_imports.push(`${id}->${imp}`);
      }
    }

    if (allowedApis && Array.isArray(b.apis)) {
      for (const api of b.apis) {
        if (!allowedApis.has(api)) unknown_apis.push(`${id}:${api}`);
      }
    }

    if (TARGET_SRI.has(b.target)) {
      if (body === null) {
        sri_issues.push(`${id}:missing`);
      } else {
        const issue = verifyIntegrity(b.integrity, body);
        if (issue) sri_issues.push(`${id}:${issue}`);
      }
    }
  }

  for (const id of Object.keys(bundles)) {
    const b0 = bundles[id];
    const b = b0 && typeof b0 === "object" && !Array.isArray(b0) ? b0 : {};
    const rel = b.file;
    if (typeof rel !== "string" || !rel || !isInsideDist(rel)) continue;
    const abs = path.join(distDir, rel);
    if (!fs.existsSync(abs) || !fs.statSync(abs).isFile()) continue;
    const body = readBody(abs);
    const sourceMap = extractSourceMap(distDir, abs, body);
    const found = scanSecrets(rel, body, sourceMap);
    for (const f of found) secret_leaks.push(f);
  }

  missing_files.sort();
  missing_imports.sort();
  unknown_apis.sort();
  sri_issues.sort();
  secret_leaks.sort((a, b) =>
    a.bundleFile.localeCompare(b.bundleFile) ||
    a.genLine - b.genLine ||
    a.genCol - b.genCol ||
    a.kind.localeCompare(b.kind)
  );

  const ok =
    orphans.length === 0 &&
    missing_files.length === 0 &&
    missing_imports.length === 0 &&
    unknown_apis.length === 0 &&
    sri_issues.length === 0 &&
    cycles.length === 0 &&
    secret_leaks.length === 0;

  return {
    ok,
    orphans,
    missing_files,
    missing_imports,
    unknown_apis,
    sri_issues,
    cycles,
    secret_leaks,
  };
}

/* ============================================================
 * 3) Benchmark
 * ============================================================ */

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "bundles"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const manifests = [];
  for (let i = 0; i < 400; i++) {
    manifests.push({
      manifest_version: 3,
      name: `ext-${i}`,
      description: i % 8 === 0 ? `<p>ext ${i}</p><script>x()</script>` : `ext ${i}`,
      permissions: i % 5 === 0 ? ["storage", "debugger"] : ["storage", "tabs"],
      host_permissions: ["https://api.public.test/*"],
      content_security_policy: { extension_pages: "script-src 'self'; object-src 'none'" },
      content_scripts: [{ matches: ["https://app.public.test/*"], js: ["bundles/c.mjs"], world: "ISOLATED" }],
      metadata: { author: "team" },
    });
  }
  const bundles = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "bg" : `mod-${i}`;
    const rel = `bundles/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const n = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    bundles[id] = { file: rel, target: i === 0 ? "background" : "shared", integrity: sri, imports: i === 0 ? [] : ["bg"], apis: ["storage"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/apis.json"), JSON.stringify({ allowedApis: ["storage", "tabs"] }));
  fs.writeFileSync(path.join(dir, "extension-build.json"), JSON.stringify({ entry: "bg", apiSchema: "schemas/apis.json", bundles }));
  return manifests;
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_extguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const manifests = makeBenchFixtures(dir);
  const t0 = performance.now();
  let lastC, lastA;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 200; j++) {
      for (const mm of manifests) lastC = cleanManifest(mm);
    }
    lastA = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), cleaned: manifests.length, last_ok: lastC.ok, audit_ok: lastA.ok }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanManifest(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node extguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}

