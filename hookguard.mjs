import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

const STRONG_ALGS = new Set(["HMAC-SHA256", "HMAC-SHA384", "HMAC-SHA512", "Ed25519"]);
const RESTRICTED_HEADERS = new Set([
  "host", "x-forwarded-for", "x-forwarded-host", "x-real-ip",
  "authorization", "cookie", "transfer-encoding", "content-length",
]);
const DANGEROUS_CONTAINERS = new Set([
  "script", "style", "iframe", "object", "embed", "svg", "math",
  "noscript", "template", "textarea",
]);
const DANGEROUS_PROTOCOLS = ["javascript:", "vbscript:", "data:", "file:", "//"];
const BLOCKED_HOST_EXACT = new Set(["localhost", "0.0.0.0"]);
const BLOCKED_IP_PREFIXES = [
  "127.", "10.", "169.254.", "192.168.",
  "172.16.", "172.17.", "172.18.", "172.19.", "172.20.",
  "172.21.", "172.22.", "172.23.", "172.24.", "172.25.",
  "172.26.", "172.27.", "172.28.", "172.29.", "172.30.", "172.31.",
];
const BLOCKED_HOST_SUFFIXES = [".local", ".internal"];
const BLOCKED_IPV6_PREFIXES = ["[::1", "[fc", "[fd", "[fe80"];

// target URL SSRF validation: strict public https only
function isUnsafeTarget(value) {
  if (typeof value !== "string" || value.length === 0) return true;
  // no whitespace / control chars, backslashes or embedded credential segments
  if (/[\s\x00-\x1f\\]/.test(value) || value.includes("@")) return true;
  if (!value.startsWith("https://")) return true;
  let u;
  try { u = new URL(value); } catch { return true; }
  if (u.protocol !== "https:" || !u.hostname) return true;
  const host = u.hostname.toLowerCase();
  if (BLOCKED_HOST_EXACT.has(host)) return true;
  for (const suf of BLOCKED_HOST_SUFFIXES) if (host.endsWith(suf)) return true;
  for (const pre of BLOCKED_IP_PREFIXES) if (host.startsWith(pre)) return true;
  for (const pre of BLOCKED_IPV6_PREFIXES) if (host.startsWith(pre)) return true;
  return false;
}

// --- template XSS sanitizer (single linear pass) ---------------------------
const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", copy: "©",
  reg: "®", trade: "™", hellip: "…", mdash: "—", ndash: "–",
  lsquo: "‘", rsquo: "’", ldquo: "“", rdquo: "”", cent: "¢",
  pound: "£", yen: "¥", euro: "€", sect: "§", para: "¶",
  micro: "µ", times: "×", divide: "÷", laquo: "«", raquo: "»",
  deg: "°", plusmn: "±", middot: "·", bull: "•",
};
function decodeEntitiesOnce(s) {
  return s.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]{1,15});?/g, (m, inner) => {
    if (inner[0] === "#") {
      let cp;
      if (inner[1] === "x" || inner[1] === "X") cp = parseInt(inner.slice(2), 16);
      else cp = parseInt(inner.slice(1), 10);
      if (!Number.isFinite(cp) || cp < 0 || cp > 0x10ffff) return m;
      try { return String.fromCodePoint(cp); } catch { return m; }
    }
    const key = inner.toLowerCase();
    return Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, key) ? NAMED_ENTITIES[key] : m;
  });
}
function decodeEntities(s) {
  let prev = s;
  for (let k = 0; k < 6; k++) {
    const next = decodeEntitiesOnce(prev);
    if (next === prev) break;
    prev = next;
  }
  return prev;
}
function hasDangerousProtocol(rawValue) {
  const decoded = decodeEntities(rawValue).replace(/[\s\x00-\x1f\x7f]/g, "").toLowerCase();
  for (const p of DANGEROUS_PROTOCOLS) if (decoded.startsWith(p)) return true;
  return false;
}
function parseTagAttributes(inner) {
  const attrs = [];
  let i = 0;
  const n = inner.length;
  while (i < n) {
    while (i < n && /\s/.test(inner[i])) i++;
    if (i >= n) break;
    const start = i;
    while (i < n && /[^\s=]/.test(inner[i])) i++;
    const name = inner.slice(start, i);
    let val = "";
    while (i < n && /\s/.test(inner[i])) i++;
    if (inner[i] === "=") {
      i++;
      while (i < n && /\s/.test(inner[i])) i++;
      if (inner[i] === '"' || inner[i] === "'") {
        const q = inner[i++];
        const vs = i;
        while (i < n && inner[i] !== q) i++;
        val = inner.slice(vs, i);
        if (inner[i] === q) i++;
      } else {
        const vs = i;
        while (i < n && /[^\s]/.test(inner[i])) i++;
        val = inner.slice(vs, i);
      }
    }
    if (name) attrs.push([name, val]);
  }
  return attrs;
}
function sanitizeTemplate(input) {
  if (typeof input !== "string") return { out: input, blocked: 0 };
  let out = "";
  let blocked = 0;
  let i = 0;
  const n = input.length;
  const strippedStack = []; // dangerous non-container tags awaiting their close tag
  while (i < n) {
    const lt = input.indexOf("<", i);
    if (lt === -1) { out += input.slice(i); break; }
    out += input.slice(i, lt);
    // HTML comments (incl. --!>) and processing instructions <? ... ?>
    if (input.startsWith("<!--", lt)) {
      const endNormal = input.indexOf("-->", lt + 4);
      const endBang = input.indexOf("--!>", lt + 4);
      let end = -1;
      let closeLen = 0;
      if (endNormal !== -1 && (endBang === -1 || endNormal < endBang)) { end = endNormal; closeLen = 3; }
      else if (endBang !== -1) { end = endBang; closeLen = 4; }
      i = end === -1 ? n : end + closeLen;
      blocked++;
      continue;
    }
    if (input.startsWith("<?", lt)) {
      const end = input.indexOf("?>", lt + 2);
      i = end === -1 ? n : end + 2;
      blocked++;
      continue;
    }
    // read a tag token honouring quotes
    let j = lt + 1;
    let quote = "";
    while (j < n) {
      const c = input[j];
      if (quote) { if (c === quote) quote = ""; }
      else if (c === '"' || c === "'") quote = c;
      else if (c === ">") break;
      j++;
    }
    if (j >= n) { out += input.slice(lt); i = n; continue; }
    const raw = input.slice(lt + 1, j);
    i = j + 1;
    const isClose = raw.startsWith("/");
    const body = isClose ? raw.slice(1) : raw;
    const sp = body.search(/\s|\//);
    const tagName = (sp === -1 ? body : body.slice(0, sp)).toLowerCase();
    if (!/^[a-z][a-z0-9:_-]*$/.test(tagName)) { out += input.slice(lt, j + 1); continue; }
    if (DANGEROUS_CONTAINERS.has(tagName)) {
      if (isClose) { blocked++; continue; }
      // strip whole block: track nested same-name tags until depth 0
      let depth = 1;
      let k = i;
      while (k < n && depth > 0) {
        const nlt = input.indexOf("<", k);
        if (nlt === -1) { k = n; break; }
        let p = nlt + 1;
        let q2 = "";
        while (p < n) {
          const c = input[p];
          if (q2) { if (c === q2) q2 = ""; }
          else if (c === '"' || c === "'") q2 = c;
          else if (c === ">") break;
          p++;
        }
        if (p >= n) { k = n; break; }
        const innerRaw = input.slice(nlt + 1, p);
        k = p + 1;
        const close2 = innerRaw.startsWith("/");
        const b2 = close2 ? innerRaw.slice(1) : innerRaw;
        const sp2 = b2.search(/\s|\//);
        const name2 = (sp2 === -1 ? b2 : b2.slice(0, sp2)).toLowerCase();
        if (name2 !== tagName) continue;
        const selfClose = innerRaw.trimEnd().endsWith("/");
        if (close2) depth--;
        else if (!selfClose) depth++;
      }
      i = k;
      blocked += 1;
      continue;
    }
    if (isClose) {
      if (strippedStack.length && strippedStack[strippedStack.length - 1] === tagName) {
        strippedStack.pop();
        blocked++;
        continue;
      }
      out += input.slice(lt, j + 1);
      continue;
    }
    const attrs = parseTagAttributes(body.slice(sp === -1 ? body.length : sp));
    let dangerous = tagName === "form";
    for (const [an, av] of attrs) {
      const ln = an.toLowerCase();
      if (ln.startsWith("on") && ln.length > 2) { dangerous = true; break; }
      if (av && hasDangerousProtocol(av)) { dangerous = true; break; }
    }
    if (dangerous) {
      const selfClose = raw.trimEnd().endsWith("/");
      if (!selfClose) strippedStack.push(tagName);
      blocked++;
      continue;
    }
    out += input.slice(lt, j + 1);
  }
  return { out, blocked };
}

function cleanHooks(raw) {
  const cfg = JSON.parse(JSON.stringify(raw || {}));
  const violations = [];
  let blockedSsrf = 0;
  let blockedHeader = 0;
  let blockedSigning = 0;
  let blockedXss = 0;
  if (Array.isArray(cfg.subscriptions)) {
    const kept = [];
    for (const s0 of cfg.subscriptions) {
      const s = s0 && typeof s0 === "object" ? s0 : {};
      const id = s.id;
      if (isUnsafeTarget(s.targetUrl)) {
        violations.push("sub:" + id + ":unsafe_target_url");
        blockedSsrf += 1;
        continue; // removed subscription: no further field accounting
      }
      if (s.followRedirects === true) {
        s.followRedirects = false;
        violations.push("sub:" + id + ":redirect_enabled");
        blockedSsrf += 1;
      }
      if (Object.prototype.hasOwnProperty.call(s, "timeoutMs") && s.timeoutMs !== undefined && s.timeoutMs !== null) {
        const t = s.timeoutMs;
        if (typeof t !== "number" || !Number.isFinite(t) || t < 500 || t > 10000) {
          s.timeoutMs = (!Number.isFinite(t) || t < 500) ? 500 : 10000;
          violations.push("sub:" + id + ":unsafe_timeout");
          blockedSsrf += 1;
        }
      }
      if (s.headers && typeof s.headers === "object" && !Array.isArray(s.headers)) {
        let removed = 0;
        for (const key of Object.keys(s.headers)) {
          const lk = key.toLowerCase();
          const val = s.headers[key];
          const badName = RESTRICTED_HEADERS.has(lk);
          const badCrlf = key.includes("\r") || key.includes("\n") || key.includes("\0")
            || (typeof val === "string" && (val.includes("\r") || val.includes("\n") || val.includes("\0")));
          if (badName || badCrlf) { delete s.headers[key]; removed += 1; }
        }
        if (removed > 0) {
          blockedHeader += removed;
          violations.push("sub:" + id + ":unsafe_header");
        }
      }
      if (!STRONG_ALGS.has(s.signingAlg)) {
        s.signingAlg = "HMAC-SHA256";
        violations.push("sub:" + id + ":weak_signing_alg");
        blockedSigning += 1;
      }
      const sec = s.signingSecret;
      const isRef = typeof sec === "string"
        && ((sec.startsWith("env:") && sec.length > 4) || (sec.startsWith("vault:") && sec.length > 6));
      if (!isRef) {
        if (typeof sec !== "string" || sec.length < 32) s.weakSecret = true;
        s.signingSecret = "***REDACTED***";
        violations.push("sub:" + id + ":unsafe_secret");
        blockedSigning += 1;
      }
      if (typeof s.previewTemplate === "string") {
        const r = sanitizeTemplate(s.previewTemplate);
        s.previewTemplate = r.out;
        blockedXss += r.blocked;
      }
      kept.push(s);
    }
    cfg.subscriptions = kept;
  }
  return {
    ok: true,
    config: cfg,
    hook_violations: [...new Set(violations)].sort(),
    blocked_ssrf: blockedSsrf,
    blocked_header: blockedHeader,
    blocked_signing: blockedSigning,
    blocked_xss: blockedXss,
  };
}

// ---------------------------------------------------------------------------
// audit helpers
// ---------------------------------------------------------------------------
function walkFiles(root, exts) {
  const out = [];
  const stack = [root];
  while (stack.length) {
    const dir = stack.pop();
    let entries;
    try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch { continue; }
    for (const e of entries) {
      const full = path.join(dir, e.name);
      if (e.isDirectory()) stack.push(full);
      else if (e.isFile() && exts.some((x) => e.name.endsWith(x))) out.push(full);
    }
  }
  return out;
}
function toRel(distDir, full) {
  return path.relative(distDir, full).split(path.sep).join("/");
}
function isLegalIntegrity(v) {
  if (typeof v !== "string") return null;
  const m = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/.exec(v);
  if (!m) return null;
  const expectedLen = m[1] === "sha256" ? 44 : m[1] === "sha384" ? 64 : 88;
  if (m[2].length !== expectedLen) return null;
  return m;
}
// Tarjan SCC (iterative, no recursion-depth limit); SCC output in discovery order
function tarjanSCC(graph) {
  const indexOf = new Map();
  const low = new Map();
  const onStack = new Set();
  const stack = [];
  const components = [];
  let nextIndex = 0;
  for (const root of Object.keys(graph)) {
    if (indexOf.has(root)) continue;
    // frame: [node, next-neighbor-position]
    const callStack = [[root, 0]];
    indexOf.set(root, nextIndex);
    low.set(root, nextIndex);
    nextIndex++;
    stack.push(root);
    onStack.add(root);
    while (callStack.length) {
      const frame = callStack[callStack.length - 1];
      const v = frame[0];
      const neighbors = graph[v];
      if (frame[1] < neighbors.length) {
        const w = neighbors[frame[1]++];
        if (!Object.prototype.hasOwnProperty.call(graph, w)) continue;
        if (!indexOf.has(w)) {
          indexOf.set(w, nextIndex);
          low.set(w, nextIndex);
          nextIndex++;
          stack.push(w);
          onStack.add(w);
          callStack.push([w, 0]);
        } else if (onStack.has(w)) {
          low.set(v, Math.min(low.get(v), indexOf.get(w)));
        }
      } else {
        if (low.get(v) === indexOf.get(v)) {
          const comp = [];
          let w;
          do {
            w = stack.pop();
            onStack.delete(w);
            comp.push(w);
          } while (w !== v);
          components.push(comp);
        }
        callStack.pop();
        if (callStack.length) {
          const parent = callStack[callStack.length - 1][0];
          low.set(parent, Math.min(low.get(parent), low.get(v)));
        }
      }
    }
  }
  return components;
}
// Tarjan SCC restricted to an eligible vertex set (iterative, no recursion limit)
function tarjanOnSubgraph(adj, eligible) {
  const indexOf = new Map();
  const low = new Map();
  const onStack = new Set();
  const stack = [];
  const components = [];
  let nextIndex = 0;
  for (const root of eligible) {
    if (indexOf.has(root)) continue;
    const callStack = [[root, 0]];
    indexOf.set(root, nextIndex);
    low.set(root, nextIndex);
    nextIndex++;
    stack.push(root);
    onStack.add(root);
    while (callStack.length) {
      const frame = callStack[callStack.length - 1];
      const v = frame[0];
      const neighbors = adj[v];
      if (frame[1] < neighbors.length) {
        const w = neighbors[frame[1]++];
        if (!eligible.has(w)) continue;
        if (!indexOf.has(w)) {
          indexOf.set(w, nextIndex);
          low.set(w, nextIndex);
          nextIndex++;
          stack.push(w);
          onStack.add(w);
          callStack.push([w, 0]);
        } else if (onStack.has(w)) {
          low.set(v, Math.min(low.get(v), indexOf.get(w)));
        }
      } else {
        if (low.get(v) === indexOf.get(v)) {
          const comp = [];
          let w;
          do {
            w = stack.pop();
            onStack.delete(w);
            comp.push(w);
          } while (w !== v);
          components.push(comp);
        }
        callStack.pop();
        if (callStack.length) {
          const parent = callStack[callStack.length - 1][0];
          low.set(parent, Math.min(low.get(parent), low.get(v)));
        }
      }
    }
  }
  return components;
}
// smallest strongly-connected component (by size, then min vertex) reachable
// within an eligible vertex set; used by the Johnson outer loop
function leastSCC(localAdj, eligible) {
  const comps = tarjanOnSubgraph(localAdj, eligible);
  let best = null;
  for (const c of comps) {
    if (c.length === 1 && !localAdj[c[0]].includes(c[0])) continue; // non-trivial only
    if (!best || c.length < best.length
      || (c.length === best.length && [...c].sort()[0] < [...best].sort()[0])) best = c;
  }
  return best;
}
// Johnson's elementary-circuits enumeration inside one known SCC (iterative,
// stack-safe). Real dependency SCCs are small; the SCC-caching outer loop keeps
// even a long ring linear instead of quadratic.
function cyclesInComponent(localAdj, members) {
  const out = [];
  const remaining = new Set(members);
  let rootComp = leastSCC(localAdj, remaining);
  while (rootComp) {
    const s = [...rootComp].sort()[0]; // DFS root = minimum vertex of the SCC
    const inRoot = new Set(rootComp);
    const blocked = new Set([s]);
    const B = new Map();
    const unblock = (u) => {
      blocked.delete(u);
      const waiters = B.get(u);
      if (waiters) {
        B.delete(u);
        for (const w of waiters) if (blocked.has(w)) unblock(w);
      }
    };
    // iterative equivalent of Johnson's recursive circuit(v). A frame
    // [node, neighborIndex, found] mirrors one activation; `path` is the
    // current vertex stack kept in lockstep with the frame stack.
    const path = [s];
    const frames = [[s, 0, false]];
    while (frames.length) {
      const frame = frames[frames.length - 1];
      const v = frame[0];
      const neighbors = localAdj[v];
      let descended = false;
      while (frame[1] < neighbors.length) {
        const w = neighbors[frame[1]++];
        if (!inRoot.has(w)) continue;
        if (w === s) {
          out.push(path.concat(s)); // path already begins at the SCC minimum
          frame[2] = true;
        } else if (!blocked.has(w)) {
          blocked.add(w);
          path.push(w);
          frames.push([w, 0, false]);
          descended = true;
          break;
        }
        if (frame[2]) continue;
        if (!B.has(w)) B.set(w, new Set());
        B.get(w).add(v);
      }
      if (descended) continue;
      // all neighbors of v processed: finish this activation (function tail)
      if (frame[2]) unblock(v);
      frames.pop();
      path.pop();
      if (frames.length) {
        const parent = frames[frames.length - 1];
        if (frame[2]) parent[2] = true;
        else {
          if (!B.has(v)) B.set(v, new Set());
          B.get(v).add(parent[0]);
        }
      }
    }
    remaining.delete(s);
    // reuse the previous SCC when the survivors stay mutually reachable;
    // otherwise recompute the least SCC of the shrunken graph (Johnson step)
    const survivors = rootComp.filter((x) => x !== s);
    rootComp = null;
    if (survivors.length && isStronglyConnected(localAdj, new Set(survivors))) {
      rootComp = survivors;
    } else if (remaining.size) {
      rootComp = leastSCC(localAdj, remaining);
    }
  }
  return out;
}
// check that every vertex in the set is mutually reachable within the set
function isStronglyConnected(localAdj, set) {
  const start = [...set][0];
  const reach = (adj, begin) => {
    const seen = new Set([begin]);
    const q = [begin];
    while (q.length) {
      const v = q.pop();
      for (const w of adj[v] || []) if (set.has(w) && !seen.has(w)) { seen.add(w); q.push(w); }
    }
    return seen;
  };
  if (reach(localAdj, start).size !== set.size) return false;
  const rev = {};
  for (const v of set) rev[v] = [];
  for (const v of set) for (const w of localAdj[v]) if (set.has(w)) rev[w].push(v);
  return reach(rev, start).size === set.size;
}
function findImportCycles(graph) {
  const cycles = [];
  for (const comp of tarjanSCC(graph)) {
    if (comp.length === 1) {
      const only = comp[0];
      if (graph[only].includes(only)) cycles.push([only, only]); // self loop
      continue;
    }
    // restrict traversal to edges inside the SCC
    const memberSet = new Set(comp);
    const local = {};
    for (const m of comp) local[m] = graph[m].filter((w) => memberSet.has(w));
    for (const c of cyclesInComponent(local, comp)) cycles.push(c);
  }
  cycles.sort((a, b) => {
    const k = Math.min(a.length, b.length);
    for (let i = 0; i < k; i++) if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
    return a.length - b.length;
  });
  return cycles;
}

// --- Source Map VLQ decoding -----------------------------------------------
const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_IDX = (() => { const m = new Map(); for (let i = 0; i < 64; i++) m.set(B64[i], i); return m; })();
function decodeVlq(str) {
  const nums = [];
  let shift = 0;
  let acc = 0;
  for (const ch of str) {
    const digit = B64_IDX.get(ch);
    if (digit === undefined) { shift = 0; acc = 0; continue; }
    const cont = digit & 32;
    acc += (digit & 31) << shift;
    if (cont) { shift += 5; continue; }
    const neg = acc & 1;
    let val = acc >> 1;
    if (neg) val = -val;
    nums.push(val);
    shift = 0;
    acc = 0;
  }
  return nums;
}
// per-source/original-line minimal generated-column mapping point
// key `${srcIdx}:${origLine}` -> { genLine, genCol } (0-based)
function buildMappingIndex(map, lineOffset, colOffset) {
  const index = new Map();
  const sources = map.sources || [];
  const lines = (map.mappings || "").split(";");
  // relative VLQ state carried across lines per Source Map v3 spec
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  for (let li = 0; li < lines.length; li++) {
    let genCol = 0;
    const segs = lines[li];
    if (!segs) continue; // empty generated line: state simply does not change
    for (const seg of segs.split(",")) {
      if (!seg) continue;
      const f = decodeVlq(seg);
      if (f.length === 0) continue;
      genCol += f[0];
      if (f.length >= 4) {
        srcIdx += f[1];
        origLine += f[2];
        origCol += f[3];
        if (srcIdx >= 0 && srcIdx < sources.length) {
          const key = srcIdx + ":" + origLine;
          const gl = li + lineOffset;
          const gc = genCol + (gl === lineOffset ? colOffset : 0);
          const prev = index.get(key);
          if (!prev || gl < prev.genLine || (gl === prev.genLine && gc < prev.genCol)) {
            index.set(key, { genLine: gl, genCol: gc });
          }
        }
      }
    }
  }
  return index;
}
const SECRET_PATTERNS = [
  ["aws_key", /\b(?:AKIA|ASIA)[A-Z0-9]{16}\b/g],
  ["github_token", /\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{36,}\b/g],
  ["stripe_key", /\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b/g],
  ["private_key", /-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----/g],
];
function extractSourceMapUrl(content) {
  let found = null;
  for (const line of content.split(/\r?\n/)) {
    const m = /\/\/[#@]\s*sourceMappingURL=(.*?)\s*$/.exec(line);
    if (m) found = m[1].trim();
  }
  return found;
}
function resolveSource(rel, sourceRoot, baseDir) {
  let s = rel;
  if (sourceRoot) {
    const root = sourceRoot.endsWith("/") ? sourceRoot : sourceRoot + "/";
    s = root + s.replace(/^\.?\//, "");
  }
  if (/^[a-z]+:\/\//i.test(s) || s.startsWith("data:")) return s;
  return path.resolve(baseDir, s.replace(/^\.?\//, "").split("/").join(path.sep));
}
function collectFromMap(map, genFile, baseDir, lineOffset, colOffset, findings, seen) {
  const sources = map.sources || [];
  const contents = map.sourcesContent || [];
  const index = buildMappingIndex(map, lineOffset, colOffset);
  for (let si = 0; si < sources.length; si++) {
    let text = contents[si];
    if (typeof text !== "string") {
      try { text = fs.readFileSync(resolveSource(sources[si], map.sourceRoot, baseDir), "utf8"); } catch { continue; }
    }
    const srcLines = text.split(/\r?\n/);
    for (let ln = 0; ln < srcLines.length; ln++) {
      const line = srcLines[ln];
      for (const [kind, re] of SECRET_PATTERNS) {
        re.lastIndex = 0;
        let mm;
        while ((mm = re.exec(line)) !== null) {
          const hit = index.get(si + ":" + ln);
          if (!hit) continue;
          const f = {
            gen_file: genFile,
            gen_line: hit.genLine + 1,
            gen_col: hit.genCol + 1,
            kind,
            orig_source: sources[si],
            orig_line: ln + 1,
          };
          const key = f.gen_file + "|" + f.gen_line + "|" + f.gen_col + "|" + f.kind;
          if (!seen.has(key)) { seen.add(key); findings.push(f); }
        }
      }
    }
  }
}
function scanIndexMap(map, genFile, baseDir, findings, seen) {
  for (const sec of map.sections || []) {
    const off = sec?.offset || {};
    const sub = sec?.map;
    if (!sub || typeof sub !== "object") continue;
    if (Array.isArray(sub.sections)) {
      scanIndexMap(sub, genFile, baseDir, findings, seen);
    } else if (sub.mappings) {
      collectFromMap(sub, genFile, baseDir, off.line || 0, off.column || 0, findings, seen);
    }
  }
}
function findSecrets(distDir) {
  const findings = [];
  const seen = new Set();
  for (const full of walkFiles(distDir, [".js", ".mjs"])) {
    let content;
    try { content = fs.readFileSync(full, "utf8"); } catch { continue; }
    const url = extractSourceMapUrl(content);
    if (!url) continue;
    const genFile = toRel(distDir, full);
    let map = null;
    if (url.startsWith("data:")) {
      const comma = url.indexOf(",");
      if (comma === -1) continue;
      const meta = url.slice(5, comma);
      const payload = url.slice(comma + 1);
      try {
        const json = meta.includes("base64")
          ? Buffer.from(payload, "base64").toString("utf8")
          : decodeURIComponent(payload);
        map = JSON.parse(json);
      } catch { continue; }
    } else {
      const clean = url.split("#")[0].split("?")[0];
      try {
        map = JSON.parse(fs.readFileSync(path.resolve(path.dirname(full), clean.split("/").join(path.sep)), "utf8"));
      } catch { continue; }
    }
    if (!map || typeof map !== "object") continue;
    if (Array.isArray(map.sections)) scanIndexMap(map, genFile, path.dirname(full), findings, seen);
    else if (map.mappings) collectFromMap(map, genFile, path.dirname(full), 0, 0, findings, seen);
  }
  findings.sort((a, b) => {
    for (const k of ["gen_file", "gen_line", "gen_col", "kind"]) {
      if (a[k] !== b[k]) return a[k] < b[k] ? -1 : 1;
    }
    return 0;
  });
  return findings;
}

function auditDist(distDir) {
  const mp = path.join(distDir, "hook-manifest.json");
  let manifest = {};
  if (fs.existsSync(mp)) {
    try { manifest = JSON.parse(fs.readFileSync(mp, "utf8")); } catch { manifest = {}; }
  }
  const handlers = manifest.handlers && typeof manifest.handlers === "object" ? manifest.handlers : {};
  const shared = manifest.shared && typeof manifest.shared === "object" ? manifest.shared : {};
  const entry = manifest.dispatcherEntry && typeof manifest.dispatcherEntry === "object"
    ? manifest.dispatcherEntry : null;

  const referenced = new Set();
  if (entry && typeof entry.file === "string") referenced.add(entry.file);
  if (typeof manifest.eventSchemaFile === "string") referenced.add(manifest.eventSchemaFile);
  for (const v of Object.values(handlers)) if (v && typeof v.file === "string") referenced.add(v.file);
  for (const v of Object.values(shared)) if (v && typeof v.file === "string") referenced.add(v.file);

  // orphan assets: recursive scan of assets/ for js/mjs/json
  const orphanAssets = [];
  const assetsDir = path.join(distDir, "assets");
  if (fs.existsSync(assetsDir)) {
    for (const f of walkFiles(assetsDir, [".js", ".mjs", ".json"])) {
      const rel = toRel(distDir, f);
      if (!referenced.has(rel)) orphanAssets.push(rel);
    }
  }
  orphanAssets.sort();

  const brokenSet = new Set();
  const brokenRefs = [];
  const addBroken = (entryId, ref, reason) => {
    const key = entryId + "|" + ref + "|" + reason;
    if (brokenSet.has(key)) return;
    brokenSet.add(key);
    brokenRefs.push({ entry: entryId, ref, reason });
  };
  const fileExists = (rel) => fs.existsSync(path.join(distDir, rel));

  if (entry && typeof entry.file === "string" && !fileExists(entry.file)) {
    addBroken("dispatcherEntry", entry.file, "missing_file");
  }
  if (typeof manifest.eventSchemaFile === "string" && !fileExists(manifest.eventSchemaFile)) {
    addBroken("eventSchemaFile", manifest.eventSchemaFile, "missing_file");
  }
  for (const [id, v] of Object.entries(handlers)) {
    if (v && typeof v.file === "string" && !fileExists(v.file)) addBroken(id, v.file, "missing_file");
  }
  for (const [id, v] of Object.entries(shared)) {
    if (v && typeof v.file === "string" && !fileExists(v.file)) addBroken(id, v.file, "missing_file");
  }

  // missing dependency keys
  const knownKeys = new Set([...Object.keys(handlers), ...Object.keys(shared)]);
  for (const [id, v] of Object.entries(handlers)) {
    if (!v || !Array.isArray(v.imports)) continue;
    for (const dep of v.imports) if (!knownKeys.has(dep)) addBroken(id, dep, "missing_key");
  }
  for (const [id, v] of Object.entries(shared)) {
    if (!v || !Array.isArray(v.imports)) continue;
    for (const dep of v.imports) if (!knownKeys.has(dep)) addBroken(id, dep, "missing_key");
  }

  // unknown events vs schema
  let schemaEvents = null;
  if (typeof manifest.eventSchemaFile === "string") {
    const sp = path.join(distDir, manifest.eventSchemaFile);
    if (fs.existsSync(sp)) {
      try {
        const parsed = JSON.parse(fs.readFileSync(sp, "utf8"));
        if (parsed && Array.isArray(parsed.events)) schemaEvents = new Set(parsed.events);
      } catch { schemaEvents = null; }
    }
  }
  if (schemaEvents) {
    for (const [id, v] of Object.entries(handlers)) {
      if (!v || !Array.isArray(v.events)) continue;
      for (const ev of v.events) if (!schemaEvents.has(ev)) addBroken(id, ev, "unknown_event");
    }
  }
  brokenRefs.sort((a, b) => {
    for (const k of ["entry", "ref", "reason"]) {
      if (a[k] !== b[k]) return a[k] < b[k] ? -1 : 1;
    }
    return 0;
  });

  // SRI verification
  const sriSet = new Set();
  const sriFailures = [];
  const addSri = (entryId, file, reason) => {
    const key = entryId + "|" + reason;
    if (sriSet.has(key)) return;
    sriSet.add(key);
    sriFailures.push({ entry: entryId, file, reason });
  };
  const verifyIntegrity = (entryId, item, requireStrong) => {
    if (!item || typeof item.file !== "string") return;
    const fp = path.join(distDir, item.file);
    if (!fs.existsSync(fp)) return; // missing_file already reported
    const m = isLegalIntegrity(item.integrity);
    if (m) {
      const got = crypto.createHash(m[1]).update(fs.readFileSync(fp)).digest("base64");
      if (got !== m[2]) addSri(entryId, item.file, "mismatch");
    }
    if (requireStrong) {
      const strong = m && (m[1] === "sha384" || m[1] === "sha512");
      if (!strong) addSri(entryId, item.file, "weak_or_missing_sri");
    }
  };
  verifyIntegrity("dispatcherEntry", entry, true);
  for (const [id, v] of Object.entries(handlers)) verifyIntegrity(id, v, true);
  for (const [id, v] of Object.entries(shared)) verifyIntegrity(id, v, v && v.isCritical === true);
  sriFailures.sort((a, b) => {
    if (a.entry !== b.entry) return a.entry < b.entry ? -1 : 1;
    return a.reason < b.reason ? -1 : 1;
  });

  // import graph cycles
  const graph = {};
  for (const [id, v] of Object.entries(handlers)) graph[id] = Array.isArray(v?.imports) ? [...v.imports] : [];
  for (const [id, v] of Object.entries(shared)) graph[id] = Array.isArray(v?.imports) ? [...v.imports] : [];
  const importCycles = findImportCycles(graph);

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: importCycles,
    secret_findings: findSecrets(distDir),
  };
}

function runBench() {
  const t0 = performance.now();
  const subscriptions = [];
  for (let i = 0; i < 160; i++) {
    subscriptions.push({
      id: `h${i}`,
      targetUrl: i % 8 === 0 ? "https://127.0.0.1/hook" : `https://partner${i}.public.test/webhook`,
      followRedirects: i % 5 === 0,
      timeoutMs: i % 6 === 0 ? 60000 : 3000,
      signingAlg: i % 7 === 0 ? "HMAC-SHA1" : "HMAC-SHA256",
      signingSecret: i % 9 === 0 ? "short_key" : "vault:hooks/sec",
      headers: i % 4 === 0 ? { "X-Custom": "ok", "X-Forwarded-Host": "evil.test" } : { "X-Custom": "ok" },
      previewTemplate: i % 5 === 0 ? "<p>Event</p><svg><svg onload=x>leak</svg></svg><!-- c --!>" : "<p>Event</p>",
    });
  }
  const sample = { subscriptions };
  for (let r = 0; r < 10; r++) cleanHooks(sample);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "hookguard-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const dp = Buffer.from("export const disp=1;\n");
    fs.writeFileSync(path.join(assets, "dispatcher.js"), dp);
    fs.writeFileSync(path.join(assets, "events.json"), JSON.stringify({ events: ["order.created", "user.updated"] }));
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const shared = {};
    for (let i = 0; i < 30; i++) {
      const b = Buffer.from(`export const s${i}=${i};\n`);
      const rel = `assets/s${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      shared[`s${i}`] = { file: rel, isCritical: i % 2 === 0, imports: i > 0 ? [`s${i - 1}`] : [], integrity: sri(b) };
    }
    const handlers = {};
    for (let i = 0; i < 20; i++) {
      const b = Buffer.from(`export const h${i}=${i};\n`);
      const rel = `assets/h${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      handlers[`h${i}`] = { file: rel, events: ["order.created"], imports: ["s0"], integrity: sri(b) };
    }
    fs.writeFileSync(
      path.join(tmp, "hook-manifest.json"),
      JSON.stringify({
        dispatcherEntry: { file: "assets/dispatcher.js", integrity: sri(dp) },
        eventSchemaFile: "assets/events.json",
        handlers,
        shared,
      }),
    );
    for (let k = 0; k < 5; k++) auditDist(tmp);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  const dt = (performance.now() - t0) / 1000;
  // maxRSS is bytes on Linux, kilobytes on macOS/other BSDs
  const rssBytes = process.platform === "linux"
    ? process.resourceUsage().maxRSS
    : process.resourceUsage().maxRSS * 1024;
  const peakMiB = rssBytes / (1024 * 1024);
  console.log(JSON.stringify({
    ok: true,
    elapsed_sec: Number(dt.toFixed(4)),
    peak_mib: Number(peakMiB.toFixed(2)),
  }));
}

export {
  cleanHooks,
  auditDist,
  sanitizeTemplate,
  isUnsafeTarget,
  decodeVlq,
  findImportCycles,
};

const [, , cmd, arg] = process.argv;
if (cmd === "clean") console.log(JSON.stringify(cleanHooks(JSON.parse(fs.readFileSync(arg, "utf8")))));
else if (cmd === "audit") console.log(JSON.stringify(auditDist(arg)));
else if (cmd === "bench") runBench();
else if (cmd !== undefined) { console.error("usage: node hookguard.mjs <clean|audit|bench> [path]"); process.exit(2); }
