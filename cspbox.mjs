import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

const DEFAULT_HOST = "https://app.example.com";

const SENSITIVE_FEATURES = new Set([
  "camera",
  "microphone",
  "geolocation",
  "usb",
  "serial",
  "hid",
  "payment",
  "publickey-credentials-get",
  "display-capture",
]);

const SANDBOX_ALLOWED = new Set([
  "allow-scripts",
  "allow-same-origin",
  "allow-forms",
  "allow-popups",
  "allow-downloads",
  "allow-modals",
  "allow-top-navigation-by-user-activation",
]);

const UNSAFE_SANDBOX_TOKENS = new Set([
  "allow-top-navigation",
  "allow-popups-to-escape-sandbox",
]);

const DANGEROUS_CONTAINERS = new Set([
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
  "base",
  "meta",
]);

// Containers parsed as raw text: the first matching closing tag ends the
// block rather than nesting.
const RAW_TEXT_CONTAINERS = new Set(["script", "style", "textarea"]);
const VOID_CONTAINERS = new Set(["embed", "base", "meta"]);

const NAMED_ENTITIES = {
  amp: "&",
  lt: "<",
  gt: ">",
  quot: '"',
  apos: "'",
  colon: ":",
  tab: "\t",
  newline: "\n",
  lpar: "(",
  rpar: ")",
  sol: "/",
  nbsp: " ",
  equals: "=",
  num: "#",
  quest: "?",
  period: ".",
  comma: ",",
  semi: ";",
};

function decodeEntitiesOnce(value) {
  if (value.indexOf("&") === -1) return value;
  return value.replace(
    /&#x([0-9a-fA-F]+)(?:;)?|&#([0-9]+)(?:;)?|&([a-zA-Z][a-zA-Z0-9]*)(?:;)?/g,
    (m, hex, dec, name) => {
      if (hex !== undefined) {
        const code = parseInt(hex, 16);
        if (Number.isFinite(code) && code >= 0 && code <= 0x10ffff) {
          return String.fromCodePoint(code);
        }
        return m;
      }
      if (dec !== undefined) {
        const code = parseInt(dec, 10);
        if (Number.isFinite(code) && code >= 0 && code <= 0x10ffff) {
          return String.fromCodePoint(code);
        }
        return m;
      }
      const lower = name.toLowerCase();
      if (Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, lower)) {
        return NAMED_ENTITIES[lower];
      }
      return m;
    },
  );
}

function decodeEntities(value) {
  let cur = value;
  for (let round = 0; round < 5; round++) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function isPrivateHost(host) {
  const h = host.toLowerCase();
  if (h === "localhost") return true;
  if (h.endsWith(".local") || h.endsWith(".internal")) return true;
  if (h === "0.0.0.0") return true;
  if (h.startsWith("127.") || h.startsWith("10.")) return true;
  if (h.startsWith("169.254.") || h.startsWith("192.168.")) return true;
  if (/^172\.(?:1[6-9]|2\d|3[01])\./.test(h)) return true;
  if (h === "[::1]" || h === "::1") return true;
  if (h.startsWith("[fc") || h.startsWith("[fd") || h.startsWith("[fe80")) return true;
  if (h.includes("*")) return true;
  return false;
}

// Validate an authority component (host[:port] or [ipv6][:port]).
// Returns the hostname when public/safe, otherwise null.
function safeAuthorityHost(authority) {
  if (typeof authority !== "string" || authority.length === 0) return null;
  if (authority.includes("@") || authority.includes("*")) return null;
  let host;
  if (authority.startsWith("[")) {
    const close = authority.indexOf("]");
    if (close === -1) return null;
    host = authority.slice(0, close + 1);
    const rest = authority.slice(close + 1);
    if (rest !== "" && !/^:\d+$/.test(rest)) return null;
  } else {
    const colon = authority.indexOf(":");
    host = colon === -1 ? authority : authority.slice(0, colon);
    if (colon !== -1 && !/^\d+$/.test(authority.slice(colon + 1))) return null;
  }
  if (host.length === 0) return null;
  if (isPrivateHost(host)) return null;
  return host;
}

// Strict public Origin: exactly https://<authority>, with no
// path/query/hash/@/* and a public unicast hostname.
function isSafeOrigin(value) {
  if (typeof value !== "string") return false;
  const s = value.trim();
  const m = /^https:\/\/([^/?#@\s]+)$/.exec(s);
  if (!m) return false;
  return safeAuthorityHost(m[1]) !== null;
}

function isSafeIframeSrc(value) {
  if (typeof value !== "string") return false;
  const s = value.trim();
  if (s.length === 0) return false;
  if (/[\x00-\x1f\x7f]/.test(s)) return false;
  if (/^https:\/\//i.test(s)) {
    if (!s.startsWith("https://")) return false;
    const rest = s.slice("https://".length);
    const m = /^([^/?#]+)(?:[/?#]|$)/.exec(rest);
    if (!m) return false;
    return safeAuthorityHost(m[1]) !== null;
  }
  if (s.startsWith("//") || s.includes("//")) return false;
  if (s.includes("..") || s.includes("\\")) return false;
  if (/^[a-zA-Z][a-zA-Z0-9+.\-]*:/.test(s)) return false;
  return true;
}

function analyzeTagDanger(tagText) {
  let end = tagText.length;
  if (tagText.endsWith("/>")) end -= 2;
  else if (tagText.endsWith(">")) end -= 1;
  let p = 1;
  while (p < end && !/[\s/>]/.test(tagText[p])) p += 1;
  while (p < end) {
    while (p < end && /[\s/]/.test(tagText[p])) p += 1;
    if (p >= end) break;
    const nameStart = p;
    while (p < end && !/[\s"'>/=]/.test(tagText[p])) p += 1;
    const rawName = tagText.slice(nameStart, p);
    if (rawName.length === 0) {
      p += 1;
      continue;
    }
    let q = p;
    while (q < end && /\s/.test(tagText[q])) q += 1;
    let value = null;
    if (tagText[q] === "=") {
      q += 1;
      while (q < end && /\s/.test(tagText[q])) q += 1;
      if (tagText[q] === '"' || tagText[q] === "'") {
        const quote = tagText[q];
        q += 1;
        const vstart = q;
        while (q < end && tagText[q] !== quote) q += 1;
        value = tagText.slice(vstart, q);
        if (q < end) q += 1;
      } else {
        const vstart = q;
        while (q < end && !/[\s>]/.test(tagText[q])) q += 1;
        value = tagText.slice(vstart, q);
      }
      p = q;
    }
    const normalizedName = decodeEntities(rawName)
      .replace(/[\s\x00-\x1f\x7f]/g, "")
      .toLowerCase();
    if (/^on[a-z]/.test(normalizedName)) return true;
    if (value !== null) {
      const compact = decodeEntities(value)
        .replace(/[\s\x00-\x1f\x7f]/g, "")
        .toLowerCase();
      if (
        /javascript:|vbscript:|data:|file:|blob:/.test(compact) ||
        compact.startsWith("//")
      ) {
        return true;
      }
    }
  }
  return false;
}

// Single linear pass: strip comments / PIs, remove dangerous containers
// (with their content) and dangerous tags.
function sanitizeSrcdoc(input) {
  const n = input.length;
  const out = [];
  let i = 0;
  let blocked = 0;

  while (i < n) {
    const lt = input.indexOf("<", i);
    if (lt === -1) {
      out.push(input.slice(i));
      break;
    }
    if (lt > i) out.push(input.slice(i, lt));

    if (input.startsWith("<!--", lt)) {
      const normal = input.indexOf("-->", lt + 4);
      const bogus = input.indexOf("--!>", lt + 4);
      let endPos = -1;
      let endLen = 0;
      if (normal !== -1 && (bogus === -1 || normal < bogus)) {
        endPos = normal;
        endLen = 3;
      } else if (bogus !== -1) {
        endPos = bogus;
        endLen = 4;
      }
      blocked += 1;
      i = endPos === -1 ? n : endPos + endLen;
      continue;
    }

    if (input.startsWith("<?", lt)) {
      let endPos = input.indexOf("?>", lt + 2);
      if (endPos === -1) endPos = input.indexOf(">", lt + 2);
      blocked += 1;
      i = endPos === -1 ? n : endPos + (input[endPos] === "?" ? 2 : 1);
      continue;
    }

    let j = lt + 1;
    let quote = null;
    while (j < n) {
      const ch = input[j];
      if (quote !== null) {
        if (ch === quote) quote = null;
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === ">") {
        break;
      }
      j += 1;
    }
    if (j >= n) {
      out.push(input.slice(lt));
      break;
    }

    const tagText = input.slice(lt, j + 1);
    let k = lt + 1;
    const isClosing = input[k] === "/";
    if (isClosing) k += 1;
    while (k < j && /\s/.test(input[k])) k += 1;
    let nameEnd = k;
    while (nameEnd < j && /[A-Za-z0-9:_#&;\-]/.test(input[nameEnd])) nameEnd += 1;
    const rawName = input.slice(k, nameEnd);
    const tagName = decodeEntities(rawName).toLowerCase();
    const selfClosing = tagText.endsWith("/>");

    if (DANGEROUS_CONTAINERS.has(tagName)) {
      if (isClosing || selfClosing || VOID_CONTAINERS.has(tagName)) {
        blocked += 1;
        i = j + 1;
        continue;
      }
      let depth = 1;
      const rawText = RAW_TEXT_CONTAINERS.has(tagName);
      let pos = j + 1;
      let endPos = -1;
      while (pos < n) {
        const nlt = input.indexOf("<", pos);
        if (nlt === -1) break;
        let q = nlt + 1;
        let closing2 = false;
        if (input[q] === "/") {
          closing2 = true;
          q += 1;
        }
        while (q < n && /\s/.test(input[q])) q += 1;
        let ns = q;
        while (ns < n && /[A-Za-z0-9:_#&;\-]/.test(input[ns])) ns += 1;
        const nm = decodeEntities(input.slice(q, ns)).toLowerCase();
        if (nm === tagName) {
          if (closing2) {
            depth -= 1;
            if (depth === 0) {
              const gt = input.indexOf(">", ns);
              endPos = gt === -1 ? n : gt + 1;
              break;
            }
          } else if (!rawText) {
            depth += 1;
          }
        }
        pos = nlt + 1;
      }
      blocked += 1;
      i = endPos === -1 ? n : endPos;
      continue;
    }

    if (!isClosing && analyzeTagDanger(tagText)) {
      blocked += 1;
      i = j + 1;
      continue;
    }

    out.push(tagText);
    i = j + 1;
  }

  return { text: out.join(""), blocked };
}

function cleanConfig(raw) {
  const cfg = JSON.parse(JSON.stringify(raw || {}));
  const violations = [];
  let blockedEscape = 0;
  let blockedOrigin = 0;
  let blockedXss = 0;

  if (Array.isArray(cfg.iframes)) {
    for (const f of cfg.iframes) {
      if (!f || typeof f !== "object") continue;
      const id = String(f.id);

      if (Array.isArray(f.sandbox)) {
        const tokens = [];
        const seen = new Set();
        for (const token of f.sandbox) {
          if (typeof token !== "string") continue;
          const v = token.trim().toLowerCase();
          if (seen.has(v)) continue;
          seen.add(v);
          tokens.push(v);
        }
        const kept = [];
        let removedUnsafe = false;
        for (const token of tokens) {
          if (UNSAFE_SANDBOX_TOKENS.has(token) || !SANDBOX_ALLOWED.has(token)) {
            removedUnsafe = true;
            blockedEscape += 1;
          } else {
            kept.push(token);
          }
        }
        if (kept.includes("allow-scripts") && kept.includes("allow-same-origin")) {
          kept.splice(kept.indexOf("allow-same-origin"), 1);
          blockedEscape += 1;
          violations.push(`${id}:scripts_same_origin_escape`);
        }
        if (removedUnsafe) violations.push(`${id}:unsafe_sandbox_token`);
        f.sandbox = kept;
      }

      if (Array.isArray(f.allow)) {
        let rewritten = false;
        for (let idx = 0; idx < f.allow.length; idx++) {
          const item = f.allow[idx];
          if (typeof item !== "string") continue;
          const parts = item.trim().split(/\s+/);
          const feature = (parts[0] || "").toLowerCase();
          if (!SENSITIVE_FEATURES.has(feature)) continue;
          const values = parts.slice(1);
          const valid =
            values.length > 0 &&
            values.every((v) => {
              const lower = v.toLowerCase();
              return lower === "'none'" || lower === "'self'";
            });
          if (!valid) {
            f.allow[idx] = `${feature} 'none'`;
            rewritten = true;
            blockedEscape += 1;
          }
        }
        if (rewritten) violations.push(`${id}:sensitive_feature_delegation`);
      }

      if (typeof f.src === "string" && !isSafeIframeSrc(f.src)) {
        delete f.src;
        blockedOrigin += 1;
        violations.push(`${id}:unsafe_src`);
      }

      if (typeof f.srcdoc === "string") {
        const result = sanitizeSrcdoc(f.srcdoc);
        f.srcdoc = result.text;
        blockedXss += result.blocked;
      }
    }
  }

  if (Array.isArray(cfg.messageRoutes)) {
    for (const r of cfg.messageRoutes) {
      if (!r || typeof r !== "object") continue;
      const id = String(r.id);
      if (!isSafeOrigin(r.targetOrigin)) {
        r.targetOrigin =
          typeof cfg.hostOrigin === "string" && cfg.hostOrigin.length > 0
            ? cfg.hostOrigin
            : DEFAULT_HOST;
        blockedOrigin += 1;
        violations.push(`route:${id}:unsafe_target_origin`);
      }
      if (Array.isArray(r.allowedOrigins)) {
        const kept = [];
        let removed = false;
        for (const origin of r.allowedOrigins) {
          if (isSafeOrigin(origin)) {
            kept.push(origin);
          } else {
            removed = true;
            blockedOrigin += 1;
          }
        }
        if (removed) violations.push(`route:${id}:unsafe_allowed_origin`);
        r.allowedOrigins = kept;
      }
      if (r.allowWildcard === true) {
        r.allowWildcard = false;
        blockedOrigin += 1;
        violations.push(`route:${id}:wildcard_enabled`);
      }
    }
  }

  if (
    cfg.permissionsPolicy &&
    typeof cfg.permissionsPolicy === "object" &&
    !Array.isArray(cfg.permissionsPolicy)
  ) {
    for (const feature of Object.keys(cfg.permissionsPolicy)) {
      if (!SENSITIVE_FEATURES.has(feature)) continue;
      const values = cfg.permissionsPolicy[feature];
      if (!Array.isArray(values)) continue;
      const kept = [];
      let removed = false;
      for (const value of values) {
        if (typeof value === "string") {
          const trimmed = value.trim();
          const lower = trimmed.toLowerCase();
          if (lower === "'none'" || lower === "'self'" || isSafeOrigin(trimmed)) {
            kept.push(value);
            continue;
          }
        }
        removed = true;
        blockedEscape += 1;
      }
      if (removed) {
        violations.push(`policy:${feature}`);
        cfg.permissionsPolicy[feature] = kept.length > 0 ? kept : ["'none'"];
      }
    }
  }

  return {
    ok: true,
    config: cfg,
    sandbox_violations: [...new Set(violations)].sort(),
    blocked_escape: blockedEscape,
    blocked_origin: blockedOrigin,
    blocked_xss: blockedXss,
  };
}

const ASSET_EXT = new Set([".js", ".mjs", ".css", ".json"]);

function statSig(st) {
  return `${st.dev}:${st.ino}:${st.size}:${st.mtimeMs}`;
}

// Per-process digest cache keyed by path/size/mtime. Repeated audits over an
// unchanged dist avoid re-hashing the same bytes; nothing is retained beyond
// small base64 strings.
const DIGEST_CACHE = new Map();
const DIGEST_CACHE_LIMIT = 8192;

function fileDigest(fp, algo) {
  let st;
  try {
    st = fs.statSync(fp);
  } catch {
    return null;
  }
  if (!st.isFile()) return null;
  const key = `${algo}\u0000${fp}\u0000${st.size}\u0000${st.mtimeMs}`;
  const hit = DIGEST_CACHE.get(key);
  if (hit !== undefined) return hit;
  let digest;
  try {
    digest = crypto.createHash(algo).update(readFileCached(fp, st)).digest("base64");
  } catch {
    return null;
  }
  if (DIGEST_CACHE.size >= DIGEST_CACHE_LIMIT) DIGEST_CACHE.clear();
  DIGEST_CACHE.set(key, digest);
  return digest;
}

// Small LRU-ish buffer cache for repeated audits of an unchanged dist.
const FILE_CACHE = new Map();
const FILE_CACHE_LIMIT = 512;
const FILE_CACHE_BYTES = 8 * 1024 * 1024;
let fileCacheBytes = 0;

function readFileCached(fp, st) {
  const key = `${fp}\u0000${st.size}\u0000${st.mtimeMs}`;
  const hit = FILE_CACHE.get(key);
  if (hit !== undefined) return hit;
  const buf = fs.readFileSync(fp);
  if (buf.length <= FILE_CACHE_BYTES) {
    if (FILE_CACHE.size >= FILE_CACHE_LIMIT || fileCacheBytes + buf.length > FILE_CACHE_BYTES) {
      FILE_CACHE.clear();
      fileCacheBytes = 0;
    }
    FILE_CACHE.set(key, buf);
    fileCacheBytes += buf.length;
  }
  return buf;
}

// Walk the tree once per (dist root, directory signature set). Repeated
// audits of an unchanged tree reuse the listing.
const TREE_WALK_CACHE = new Map();
const TREE_WALK_CACHE_LIMIT = 8;

function dirSignature(root) {
  let sig = "";
  const stack = [root];
  while (stack.length > 0) {
    const dir = stack.pop();
    let st;
    try {
      st = fs.statSync(dir);
    } catch {
      continue;
    }
    sig += `${dir}:${statSig(st)}|`;
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) if (ent.isDirectory()) stack.push(path.join(dir, ent.name));
  }
  return sig;
}

function walkTree(root) {
  const sig = dirSignature(root);
  const cached = TREE_WALK_CACHE.get(sig);
  if (cached !== undefined) return cached;

  const allFiles = [];
  const assetFiles = [];
  const stack = [root];
  while (stack.length > 0) {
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
      } else if (ent.isFile()) {
        allFiles.push(full);
        const ext = path.extname(ent.name).toLowerCase();
        if (ASSET_EXT.has(ext)) {
          assetFiles.push(path.relative(root, full).split(path.sep).join("/"));
        }
      }
    }
  }
  const result = { allFiles, assetFiles };
  if (TREE_WALK_CACHE.size >= TREE_WALK_CACHE_LIMIT) TREE_WALK_CACHE.clear();
  TREE_WALK_CACHE.set(sig, result);
  return result;
}

function listAssetsRecursive(root, assetsDir) {
  const prefix = `${path.relative(root, assetsDir).split(path.sep).join("/")}/`;
  return walkTree(root)
    .assetFiles.filter((rel) => rel.startsWith(prefix))
    .map((rel) => rel);
}

function auditDist(distDir) {
  const mp = path.join(distDir, "microapp-manifest.json");
  let manifest = {};
  if (fs.existsSync(mp)) {
    try {
      manifest = JSON.parse(fs.readFileSync(mp, "utf8")) || {};
    } catch {
      manifest = {};
    }
  }
  const apps = manifest.apps && typeof manifest.apps === "object" ? manifest.apps : {};
  const shared = manifest.shared && typeof manifest.shared === "object" ? manifest.shared : {};
  const shellEntry = manifest.shellEntry && typeof manifest.shellEntry === "object" ? manifest.shellEntry : {};

  const referenced = new Set();
  if (typeof shellEntry.file === "string") referenced.add(shellEntry.file);
  for (const v of Object.values(apps)) {
    if (v?.entry) referenced.add(v.entry);
    for (const st of v?.styles || []) if (st) referenced.add(st);
  }
  for (const v of Object.values(shared)) if (v?.file) referenced.add(v.file);

  const assetsDir = path.join(distDir, "assets");
  const orphanAssets = fs.existsSync(assetsDir)
    ? listAssetsRecursive(distDir, assetsDir).filter((rel) => !referenced.has(rel))
    : [];
  orphanAssets.sort();

  const brokenRefs = [];
  const sriFailures = [];
  const seenBroken = new Set();
  const seenSri = new Set();
  const pushBroken = (entry, ref, reason) => {
    const k = `${entry}\u0000${ref}\u0000${reason}`;
    if (seenBroken.has(k)) return;
    seenBroken.add(k);
    brokenRefs.push({ entry, ref, reason });
  };
  const pushSri = (entry, file, reason) => {
    const k = `${entry}\u0000${reason}`;
    if (seenSri.has(k)) return;
    seenSri.add(k);
    sriFailures.push({ entry, file, reason });
  };

  const SRI_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/=]+)$/;

  const inspect = (id, file, integrity, requireStrong) => {
    let parsed = null;
    if (typeof integrity === "string") {
      const m = SRI_RE.exec(integrity.trim());
      if (m) parsed = { algo: m[1], digest: m[2] };
    }
    if (requireStrong && (!parsed || parsed.algo === "sha256")) {
      pushSri(id, file, "weak_or_missing_sri");
    }
    if (typeof file !== "string" || file.length === 0) return;
    const fp = path.resolve(distDir, file);
    if (parsed) {
      const got = fileDigest(fp, parsed.algo);
      if (got === null) pushBroken(id, file, "missing_file");
      else if (got !== parsed.digest) pushSri(id, file, "mismatch");
    } else {
      let exists = false;
      try {
        exists = fs.statSync(fp).isFile();
      } catch {
        exists = false;
      }
      if (!exists) pushBroken(id, file, "missing_file");
    }
  };

  inspect("shellEntry", shellEntry.file, shellEntry.integrity, true);
  for (const [k, v] of Object.entries(apps)) {
    inspect(k, v?.entry, v?.integrity, true);
  }
  for (const [k, v] of Object.entries(shared)) {
    const critical = v?.isCritical === true;
    inspect(k, v?.file, v?.integrity, critical);
  }

  // Style sheets are references too (existence only, no SRI obligation).
  for (const [k, v] of Object.entries(apps)) {
    for (const st of v?.styles || []) {
      if (typeof st !== "string" || st.length === 0) continue;
      let exists = false;
      try {
        exists = fs.statSync(path.resolve(distDir, st)).isFile();
      } catch {
        exists = false;
      }
      if (!exists) pushBroken(k, st, "missing_file");
    }
  }

  // Missing dependency keys.
  for (const [k, v] of Object.entries(apps)) {
    for (const dep of v?.sharedDeps || []) {
      if (!(dep in apps) && !(dep in shared)) pushBroken(k, dep, "missing_key");
    }
  }
  for (const [k, v] of Object.entries(shared)) {
    for (const dep of v?.imports || []) {
      if (!(dep in apps) && !(dep in shared)) pushBroken(k, dep, "missing_key");
    }
  }

  // Mount point validation.
  if (Array.isArray(manifest.mountPoints)) {
    const mounts = new Set(manifest.mountPoints);
    for (const [k, v] of Object.entries(apps)) {
      const sel = v?.containerSelector;
      if (typeof sel === "string" && !mounts.has(sel)) {
        pushBroken(k, sel, "invalid_mount");
      }
    }
  }

  brokenRefs.sort((a, b) => {
    if (a.entry !== b.entry) return a.entry < b.entry ? -1 : 1;
    if (a.ref !== b.ref) return a.ref < b.ref ? -1 : 1;
    if (a.reason !== b.reason) return a.reason < b.reason ? -1 : 1;
    return 0;
  });
  sriFailures.sort((a, b) => {
    if (a.entry !== b.entry) return a.entry < b.entry ? -1 : 1;
    if (a.reason !== b.reason) return a.reason < b.reason ? -1 : 1;
    return 0;
  });

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: findImportCycles(apps, shared),
    secret_findings: findSecrets(distDir),
  };
}

function findImportCycles(apps, shared) {
  const nodes = new Set();
  for (const k of Object.keys(apps)) nodes.add(k);
  for (const k of Object.keys(shared)) nodes.add(k);
  const adj = new Map();
  for (const n of nodes) adj.set(n, []);
  const addEdge = (from, to) => {
    if (!nodes.has(from) || !nodes.has(to)) return;
    const list = adj.get(from);
    if (!list.includes(to)) list.push(to);
  };
  for (const [k, v] of Object.entries(apps)) {
    for (const dep of v?.sharedDeps || []) if (typeof dep === "string") addEdge(k, dep);
  }
  for (const [k, v] of Object.entries(shared)) {
    for (const dep of v?.imports || []) if (typeof dep === "string") addEdge(k, dep);
  }

  const sorted = [...nodes].sort();
  const order = new Map(sorted.map((n, i) => [n, i]));
  const cycles = [];
  const seen = new Set();

  for (const start of sorted) {
    const startIdx = order.get(start);
    const stack = [start];
    const onStack = new Set([start]);
    const visit = (node) => {
      for (const next of adj.get(node)) {
        if (order.get(next) < startIdx) continue;
        if (next === start) {
          const cyc = stack.concat(start).join("\u0001");
          if (!seen.has(cyc)) {
            seen.add(cyc);
            cycles.push(stack.concat(start));
          }
          continue;
        }
        if (onStack.has(next)) continue;
        onStack.add(next);
        stack.push(next);
        visit(next);
        stack.pop();
        onStack.delete(next);
      }
    };
    visit(start);
  }

  cycles.sort(compareKeyArrays);
  return cycles;
}

function compareKeyArrays(a, b) {
  const len = Math.min(a.length, b.length);
  for (let i = 0; i < len; i++) {
    if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
  }
  return a.length - b.length;
}

// ---- source map / secret detection ----

const B64Table = (() => {
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  const t = new Int16Array(128).fill(-1);
  for (let i = 0; i < chars.length; i++) t[chars.charCodeAt(i)] = i;
  return t;
})();

function decodeMappings(mappings, offsetLine, offsetCol) {
  const points = [];
  const n = mappings.length;
  let i = 0;
  let genLine = 0;
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;

  while (i < n) {
    let genCol = 0;
    let endOfLine = false;
    while (i < n && !endOfLine) {
      const ch = mappings.charCodeAt(i);
      if (ch === 59) {
        i += 1;
        endOfLine = true;
        break;
      }
      if (ch === 44) {
        i += 1;
        continue;
      }
      const seg = [];
      // A segment is a run of VLQ values terminated by ',' ';' or EOF.
      while (i < n) {
        const c0 = mappings.charCodeAt(i);
        if (c0 === 44 || c0 === 59) break;
        let value = 0;
        let shift = 0;
        let cont = true;
        while (cont) {
          if (i >= n) break;
          const c = mappings.charCodeAt(i);
          i += 1;
          const digit = c < 128 ? B64Table[c] : -1;
          if (digit < 0) {
            cont = false;
            break;
          }
          cont = (digit & 32) !== 0;
          value += (digit & 31) << shift;
          shift += 5;
        }
        const negate = value & 1;
        value >>>= 1;
        seg.push(negate ? -value : value);
      }
      if (seg.length === 1) {
        genCol += seg[0];
      } else if (seg.length >= 4) {
        genCol += seg[0];
        srcIdx += seg[1];
        origLine += seg[2];
        origCol += seg[3];
        points.push({
          gLine: offsetLine + genLine,
          gCol: genCol + (genLine === 0 ? offsetCol : 0),
          srcIdx,
          origLine,
          origCol,
        });
      }
    }
    if (endOfLine) genLine += 1;
    else break;
  }
  return points;
}

function joinSourceRoot(sourceRoot, source) {
  if (typeof sourceRoot !== "string" || sourceRoot.length === 0) return source;
  if (/^[a-zA-Z][a-zA-Z0-9+.\-]*:/.test(source) || source.startsWith("/")) return source;
  const sep = sourceRoot.endsWith("/") ? "" : "/";
  return sourceRoot + sep + source;
}

function collectMapUnits(map, offsetLine, offsetCol, out) {
  if (!map || typeof map !== "object") return out;
  if (Array.isArray(map.sections)) {
    for (const section of map.sections) {
      if (!section || typeof section !== "object" || !section.map) continue;
      const o = section.offset || { line: 0, column: 0 };
      collectMapUnits(
        section.map,
        offsetLine + (o.line || 0),
        (o.line || 0) === 0 ? offsetCol + (o.column || 0) : o.column || 0,
        out,
      );
    }
    return out;
  }
  if (typeof map.mappings !== "string") return out;
  const sources = Array.isArray(map.sources)
    ? map.sources.map((s) => joinSourceRoot(map.sourceRoot, String(s)))
    : [];
  const contents = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
  const points = decodeMappings(map.mappings, offsetLine, offsetCol);
  out.push({ sources, contents, points });
  return out;
}

const SECRET_PATTERNS = [
  { kind: "aws_key", re: /(?:AKIA|ASIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA|ASCA)[0-9A-Z]{16}/g },
  {
    kind: "github_token",
    re: /(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{82})/g,
  },
  { kind: "stripe_key", re: /(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,99}/g },
  { kind: "private_key", re: /-----BEGIN(?:[ A-Z0-9]+)?PRIVATE KEY-----/g },
];

function extractSourceMapUrl(content) {
  const re = /\/\/[#@]\s*sourceMappingURL=([^\s'"`]+)/g;
  let last = null;
  let m;
  while ((m = re.exec(content)) !== null) last = m[1];
  return last;
}

function parseDataUrl(url) {
  const idx = url.indexOf(",");
  if (idx === -1) return null;
  const meta = url.slice(5, idx); // after "data:"
  const payload = url.slice(idx + 1);
  const isBase64 = /;base64/i.test(meta);
  try {
    const text = isBase64 ? Buffer.from(payload, "base64").toString("utf8") : decodeURIComponent(payload);
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function loadSourceMap(url, fromFile, distDir) {
  if (url.startsWith("data:")) return parseDataUrl(url);
  let rel = url;
  const q = rel.search(/[?#]/);
  if (q !== -1) rel = rel.slice(0, q);
  try {
    rel = decodeURIComponent(rel);
  } catch {
    /* keep raw */
  }
  if (/^[a-zA-Z][a-zA-Z0-9+.\-]*:/.test(rel)) return null; // remote, skip
  const fp = path.resolve(path.dirname(fromFile), rel);
  try {
    if (!fs.existsSync(fp)) return null;
    return JSON.parse(fs.readFileSync(fp, "utf8"));
  } catch {
    return null;
  }
}

function findSecrets(distDir) {
  const files = walkTree(distDir).allFiles;
  const findings = [];
  const seen = new Set();

  for (const abs of files) {
    const ext = path.extname(abs).toLowerCase();
    if (ext !== ".js" && ext !== ".mjs") continue;
    const perFile = scanFileSecrets(abs, distDir);
    for (const f of perFile) {
      const dedup = `${f.gen_file}\u0000${f.gen_line}\u0000${f.gen_col}\u0000${f.kind}`;
      if (seen.has(dedup)) continue;
      seen.add(dedup);
      findings.push(f);
    }
  }

  findings.sort((a, b) => {
    if (a.gen_file !== b.gen_file) return a.gen_file < b.gen_file ? -1 : 1;
    if (a.gen_line !== b.gen_line) return a.gen_line - b.gen_line;
    if (a.gen_col !== b.gen_col) return a.gen_col - b.gen_col;
    if (a.kind !== b.kind) return a.kind < b.kind ? -1 : 1;
    return 0;
  });
  return findings;
}

// Cache per generated-file secret scan results keyed by content signature.
const SECRET_FILE_CACHE = new Map();
const SECRET_FILE_CACHE_LIMIT = 4096;

function scanFileSecrets(abs, distDir) {
  let st;
  try {
    st = fs.statSync(abs);
  } catch {
    return [];
  }
  if (!st.isFile()) return [];
  const cacheKey = `${abs}\u0000${statSig(st)}`;
  const cached = SECRET_FILE_CACHE.get(cacheKey);
  if (cached !== undefined) return cached;

  const result = [];
  let content;
  try {
    content = readFileCached(abs, st).toString("utf8");
  } catch {
    content = null;
  }
  if (content !== null) {
    const url = extractSourceMapUrl(content);
    if (url) {
      const map = loadSourceMap(url, abs, distDir);
      if (map) {
        const genFile = path.relative(distDir, abs).split(path.sep).join("/");
        scanMapUnits(collectMapUnits(map, 0, 0, []), genFile, result);
      }
    }
  }

  if (SECRET_FILE_CACHE.size >= SECRET_FILE_CACHE_LIMIT) SECRET_FILE_CACHE.clear();
  SECRET_FILE_CACHE.set(cacheKey, result);
  return result;
}

function scanMapUnits(units, genFile, findings) {
  for (const unit of units) {
    if (!unit.points.length) continue;
    // Best mapping point per (srcIdx, origLine): smallest gCol, tie-break
    // smallest gLine.
    const best = new Map();
    for (const p of unit.points) {
      const key = `${p.srcIdx}\u0000${p.origLine}`;
      const cur = best.get(key);
      if (!cur || p.gCol < cur.gCol || (p.gCol === cur.gCol && p.gLine < cur.gLine)) {
        best.set(key, p);
      }
    }
    for (let si = 0; si < unit.sources.length; si++) {
      const src = unit.sources[si];
      const text = unit.contents[si];
      if (typeof text !== "string" || text.length === 0) continue;
      for (const pat of SECRET_PATTERNS) {
        pat.re.lastIndex = 0;
        let m;
        while ((m = pat.re.exec(text)) !== null) {
          let line = 0;
          let idx = 0;
          while (idx < m.index) {
            const ch = text.charCodeAt(idx);
            if (ch === 13) {
              if (text.charCodeAt(idx + 1) === 10) idx += 1;
              line += 1;
            } else if (ch === 10) {
              line += 1;
            }
            idx += 1;
          }
          const p = best.get(`${si}\u0000${line}`);
          if (!p) continue;
          findings.push({
            gen_file: genFile,
            gen_line: p.gLine + 1,
            gen_col: p.gCol + 1,
            kind: pat.kind,
            orig_source: src,
            orig_line: line + 1,
          });
          if (m.index === pat.re.lastIndex) pat.re.lastIndex += 1;
        }
      }
    }
  }
}

function runBench() {
  const t0 = performance.now();
  const iframes = [];
  for (let i = 0; i < 400; i++) {
    iframes.push({
      id: `f${i}`,
      src: i % 5 === 0 ? "https://127.0.0.1/embed" : `/embed/app${i}`,
      srcdoc:
        `<p>App ${i}</p>` +
        (i % 4 === 0
          ? `<svg><svg onload=alert(1)>leak</svg></svg><!-- c --!>` +
            `<script>steal()</script><a href="javascript:alert(1)">x</a>`
          : ""),
      sandbox:
        i % 3 === 0
          ? ["allow-scripts", "allow-same-origin", "allow-top-navigation", "allow-popups-to-escape-sandbox"]
          : ["allow-scripts"],
      allow: i % 6 === 0 ? ["camera *", "clipboard-read 'self'"] : ["clipboard-read 'self'"],
    });
  }
  const messageRoutes = [];
  for (let i = 0; i < 400; i++) {
    messageRoutes.push({
      id: `m${i}`,
      targetOrigin: i % 5 === 0 ? "*" : "https://partner.public.test",
      allowedOrigins: [
        "https://partner.public.test",
        ...(i % 7 === 0 ? ["http://bad.test", "https://10.0.0.1"] : []),
      ],
      allowWildcard: i % 9 === 0,
    });
  }
  const sample = {
    hostOrigin: "https://host.public.test",
    iframes,
    messageRoutes,
    permissionsPolicy: { camera: ["*"], geolocation: ["'self'", "https://10.0.0.1"] },
  };
  for (let r = 0; r < 10; r++) cleanConfig(sample);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "cspbox-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const sh = Buffer.from("export const shell=1;\n");
    fs.writeFileSync(path.join(assets, "shell.js"), sh);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const apps = {};
    const shared = {};
    for (let i = 0; i < 120; i++) {
      const b = Buffer.from(`export const s${i}=${i};\n`);
      const rel = `assets/s${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      shared[`s${i}`] = {
        file: rel,
        isCritical: i % 2 === 0,
        imports: i > 0 ? [`s${i - 1}`] : [],
        integrity: sri(b),
      };
    }
    for (let i = 0; i < 120; i++) {
      const b = Buffer.from(`export const a${i}=${i};\n`);
      const rel = `assets/a${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      apps[`app${i}`] = {
        entry: rel,
        styles: [],
        containerSelector: "#root",
        sharedDeps: ["s0"],
        integrity: sri(b),
      };
    }
    fs.writeFileSync(
      path.join(tmp, "microapp-manifest.json"),
      JSON.stringify({
        shellEntry: { file: "assets/shell.js", integrity: sri(sh) },
        mountPoints: ["#root"],
        apps,
        shared,
      }),
    );
    for (let k = 0; k < 5; k++) auditDist(tmp);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  const dt = (performance.now() - t0) / 1000;
  const rssMiB = process.resourceUsage().maxRSS / 1024;
  console.log(
    JSON.stringify({ ok: true, elapsed_sec: Number(dt.toFixed(4)), peak_rss_mib: Number(rssMiB.toFixed(1)) }),
  );
}

const [, , cmd, arg] = process.argv;
if (cmd === undefined && process.env.CSPBOX_EXPORT !== "1") {
  console.error("usage: node cspbox.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
if (process.env.CSPBOX_EXPORT === "1") {
  // Test hook: expose internals without executing the CLI.
} else if (cmd === "clean") {
  console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(arg, "utf8")))));
} else if (cmd === "audit") {
  console.log(JSON.stringify(auditDist(arg)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node cspbox.mjs <clean|audit|bench> [path]");
  process.exit(2);
}

export { cleanConfig, auditDist, sanitizeSrcdoc, isSafeOrigin, findSecrets, decodeMappings, findImportCycles };

