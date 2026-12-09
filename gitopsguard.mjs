import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

/* ========================= 共享敏感信息模式 ========================= */

const SECRET_PATTERNS = [
  { kind: "aws_access_key", re: /\bAKIA[0-9A-Z]{16}\b/ },
  { kind: "github_token", re: /\bghp_[A-Za-z0-9]{20,}\b/ },
  { kind: "gitops_token", re: /\bgitops_tok_[A-Za-z0-9]{8,}\b/ },
  { kind: "openai_api_key", re: /\bsk-[A-Za-z0-9]{20,}\b/ },
  { kind: "jwt", re: /\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b/ },
  { kind: "pem_private_key", re: /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/ },
];
const SECRET_SCAN = SECRET_PATTERNS.map((p) => ({ kind: p.kind, re: new RegExp(p.re.source, "g") }));

const SENSITIVE_NAME_RE = /(^|[_-])(token|secret|password|passwd|pwd|apikey|api[_-]?key|private[_-]?key|credential|creds|access[_-]?key)([_-]|$)/i;
const SAFE_REF_RE = /^(vault|secretRef|kms):/;

/* ========================= 主机 / 仓库地址 / 路径 / 修订判定 ========================= */

function looksLikeIpv4(h) {
  // 廉价预判：仅含数字与点，且以数字开头、包含至少一个点
  if (h.length < 7 || h.charCodeAt(0) < 48 || h.charCodeAt(0) > 57) return false;
  for (let i = 0; i < h.length; i++) {
    const c = h.charCodeAt(i);
    if (!((c >= 48 && c <= 57) || c === 46)) return false;
  }
  return true;
}

function isBlockedHost(hostname) {
  if (!hostname) return true;
  let h = String(hostname).toLowerCase().replace(/\.$/, "");
  if (h[0] === "[" && h.endsWith("]")) h = h.slice(1, -1); // Node URL.hostname 对 IPv6 保留方括号

  if (looksLikeIpv4(h)) {
    const p = h.split(".").map((x) => Number(x));
    if (p.length !== 4 || p.some((x) => Number.isNaN(x) || x > 255)) return true;
    if (p[0] === 10 || p[0] === 127 || p[0] === 0) return true;
    if (p[0] === 169 && p[1] === 254) return true;                   // 链路本地 / 云元数据 169.254.169.254
    if (p[0] === 172 && p[1] >= 16 && p[1] <= 31) return true;       // 172.16.0.0/12
    if (p[0] === 192 && p[1] === 168) return true;                   // 192.168.0.0/16
    if (p[0] >= 224) return true;                                    // 组播 / 保留
    return false;
  }

  if (h.includes(":")) {
    // IPv6：环回、未指定、链路本地、唯一本地、IPv4 映射
    if (h === "::1" || h === "::") return true;
    if (h.startsWith("fe80") || h.startsWith("fc") || h.startsWith("fd")) return true;
    if (h.startsWith("::ffff:")) {
      const v4 = h.slice(7);
      if (looksLikeIpv4(v4)) return isBlockedHost(v4);
    }
    return false;
  }

  if (h === "localhost" || h.endsWith(".localhost")) return true;
  if (h === "metadata.google.internal" || h.endsWith(".metadata.google.internal")) return true;
  if (h.endsWith(".local") || h.endsWith(".internal")) return true;
  return false;
}

function isSafeRepoUrl(value) {
  if (typeof value !== "string" || !value.startsWith("https://")) return false;
  let u;
  try {
    u = new URL(value);
  } catch {
    return false;
  }
  if (u.protocol !== "https:" || u.username !== "" || u.password !== "") return false;
  return !isBlockedHost(u.hostname);
}

function isSafeRelativePath(value) {
  return typeof value === "string" && value.length > 0 &&
    !value.startsWith("/") && !value.includes("..") && !value.includes("\\");
}

function isHex40(s) {
  if (s.length !== 40) return false;
  for (let i = 0; i < 40; i++) {
    const c = s.charCodeAt(i);
    if (!((c >= 48 && c <= 57) || (c >= 97 && c <= 102))) return false;
  }
  return true;
}
function isSemver(s) {
  // 等价于 /^v?\d+\.\d+\.\d+$/ 的手写状态机
  let i = 0;
  const n = s.length;
  if (s[0] === "v") i++;
  for (let part = 0; part < 3; part++) {
    if (part > 0) {
      if (s[i] !== ".") return false;
      i++;
    }
    const start = i;
    while (i < n && s.charCodeAt(i) >= 48 && s.charCodeAt(i) <= 57) i++;
    if (i === start) return false;
  }
  return i === n;
}
function isSafeRevision(value) {
  return typeof value === "string" && (isHex40(value) || isSemver(value));
}

/* ========================= 原型链污染键净化 ========================= */

const POLLUTION_KEYS = ["__proto__", "constructor", "prototype"];
const HAS_OWN = Object.prototype.hasOwnProperty;

function stripPollution(obj) {
  if (!obj || typeof obj !== "object") return 0;
  // 快速路径：JSON 数据几乎不会出现污染键
  if (!HAS_OWN.call(obj, "__proto__") &&
      !HAS_OWN.call(obj, "constructor") &&
      !HAS_OWN.call(obj, "prototype")) return 0;
  let n = 0;
  for (let i = 0; i < 3; i++) {
    const k = POLLUTION_KEYS[i];
    if (HAS_OWN.call(obj, k)) {
      delete obj[k];
      n++;
    }
  }
  return n;
}

/* ========================= descriptionHtml XSS 净化 ========================= */

function decodeEntities(s) {
  return s
    .replace(/&#x([0-9a-f]+);?/gi, (_, c) => String.fromCodePoint(Number.parseInt(c, 16)))
    .replace(/&#(\d+);?/g, (_, c) => String.fromCodePoint(Number.parseInt(c, 10)))
    .replace(/&colon;/gi, ":")
    .replace(/&tab;/gi, "\t")
    .replace(/&newline;/gi, "\n")
    .replace(/&semi;/gi, ";")
    .replace(/&lpar;/gi, "(")
    .replace(/&rpar;/gi, ")")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&");
}

const DANGEROUS_TAGS = ["script", "iframe", "object", "embed", "link", "meta", "base", "form", "frame", "frameset", "noscript", "template"];
const DANGEROUS_URL_ATTRS = ["href", "src", "action", "formaction", "xlink:href", "data", "poster", "background", "cite", "manifest"];
const DANGEROUS_TAG_ALT = DANGEROUS_TAGS.join("|");

function hasDangerousProtocol(raw) {
  // 浏览器会忽略协议名中的 tab/换行等空白，检测前统一剥离
  const d = decodeEntities(raw).replace(/[\t\n\r\f]/g, "");
  const m = d.match(/^\s*([a-z][a-z0-9+.\-]*):/i);
  if (!m) return false;
  const proto = m[1].toLowerCase();
  return proto !== "http" && proto !== "https"; // javascript:/data:/vbscript:/file: 等
}

function hasDangerousStyle(raw) {
  const d = decodeEntities(raw).replace(/[\t\n\r\f]/g, "").toLowerCase();
  return d.includes("expression(") || d.includes("javascript:") || d.includes("@import") || d.includes("vbscript:");
}

// 预编译正则，避免每次净化重复构造
const COMMENT_RES = [/<!--[\s\S]*?-->/g, /<!\[CDATA\[[\s\S]*?\]\]>/g, /<%[\s\S]*?%>/g];
// 任意危险标签：成对（可嵌套）、自闭合/未闭合开标签、残留闭合标签
const DANGEROUS_PAIR_ANY_RE = new RegExp(`<(?:${DANGEROUS_TAG_ALT})\\b[^>]*>[\\s\\S]*?<\\/(?:${DANGEROUS_TAG_ALT})\\s*>`, "gi");
const DANGEROUS_OPEN_ANY_RE = new RegExp(`<\\/?(?:${DANGEROUS_TAG_ALT})\\b[^>]*?\\/?>`, "gi");
const DANGEROUS_CLOSE_ANY_RE = new RegExp(`<\\/(?:${DANGEROUS_TAG_ALT})\\s*>`, "gi");
const EVENT_ATTR_RE = /\son[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi;
const URL_ATTR_RES = DANGEROUS_URL_ATTRS.map((attr) => new RegExp(`\\s${attr}\\s*=\\s*("([^"]*)"|'([^']*)'|([^\\s>]+))`, "gi"));
const STYLE_ATTR_RE = /\sstyle\s*=\s*("([^"]*)"|'([^']*)'|([^\s>]+))/gi;
const TAG_RE = /<[a-zA-Z][^>]*>/g;
// 仅当标签可能携带待审属性时才进入属性扫描
const TAG_ATTR_GATE_RE = /\s(?:on[a-z]+|href|src|action|formaction|xlink:href|data|poster|background|cite|manifest|style)\s*=/i;

// 快速闸门：不含任何危险标记的普通 HTML 直接跳过整套正则
const HTML_GATE_RE = /<!--|<!\[|<%|<\/?(script|iframe|object|embed|link|meta|base|form|frame|frameset|noscript|template)\b|\son[a-z]+\s*=|(href|src|action|formaction|xlink:href|data|poster|background|cite|manifest)\s*=|style\s*=|&(colon|tab|newline|#)|expression\(|javascript:|vbscript:|data:/i;

function sanitizeTag(tag) {
  if (!TAG_ATTR_GATE_RE.test(tag)) return tag;
  EVENT_ATTR_RE.lastIndex = 0;
  let t = tag.replace(EVENT_ATTR_RE, "");
  for (const re of URL_ATTR_RES) {
    re.lastIndex = 0;
    t = t.replace(re, (m) => {
      const v = m.slice(m.indexOf("=") + 1).trim().replace(/^['"]|['"]$/g, "");
      return hasDangerousProtocol(v) ? "" : m;
    });
  }
  STYLE_ATTR_RE.lastIndex = 0;
  return t.replace(STYLE_ATTR_RE, (m) => {
    const v = m.slice(m.indexOf("=") + 1).trim().replace(/^['"]|['"]$/g, "");
    return hasDangerousStyle(v) ? "" : m;
  });
}

function sanitizeHtml(html) {
  let s = html;
  let changed = false;

  // 阶段一：注释 / 危险标签删除，迭代到稳定（处理嵌套与编码绕过）
  for (let pass = 0; pass < 5; pass++) {
    const before = s;
    for (const re of COMMENT_RES) {
      re.lastIndex = 0;
      s = s.replace(re, "");
    }
    for (;;) {
      DANGEROUS_PAIR_ANY_RE.lastIndex = 0;
      const next = s.replace(DANGEROUS_PAIR_ANY_RE, "");
      if (next === s) break;
      s = next;
    }
    DANGEROUS_OPEN_ANY_RE.lastIndex = 0;
    s = s.replace(DANGEROUS_OPEN_ANY_RE, "");
    DANGEROUS_CLOSE_ANY_RE.lastIndex = 0;
    s = s.replace(DANGEROUS_CLOSE_ANY_RE, "");
    if (s === before) break;
    changed = true;
  }

  // 阶段二：仅对带可审属性的标签做事件/协议/style 净化
  TAG_RE.lastIndex = 0;
  const attrBefore = s;
  s = s.replace(TAG_RE, sanitizeTag);
  if (s !== attrBefore) changed = true;

  return { value: s, changed };
}

/* ========================= 预同步钩子注入特征 ========================= */

const HOOK_DANGER = ["|", ";", "&&", "||", "`", "$(", "curl ", "wget ", "nc ", "bash -c", "sh -c", "/bin/sh", "chmod +s"];
const HOOK_DANGER_RE = new RegExp(HOOK_DANGER.map((d) => d.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|"));

function hookIsDangerous(cmd) {
  return typeof cmd === "string" && cmd.length > 0 && HOOK_DANGER_RE.test(cmd);
}

function redactEnvEntry(e) {
  const name = typeof e.name === "string" ? e.name : "";
  const v = e.value;
  if (typeof v !== "string" || SAFE_REF_RE.test(v)) return false;
  if (SENSITIVE_NAME_RE.test(name) || SECRET_PATTERNS.some((p) => p.re.test(v))) {
    e.value = "<REDACTED>";
    return true;
  }
  return false;
}

function redactEnv(env) {
  if (!env || typeof env !== "object") return 0;
  let n = 0;
  if (Array.isArray(env)) {
    for (const e of env) {
      if (e && typeof e === "object" && redactEnvEntry(e)) n++;
    }
  } else {
    for (const k of Object.keys(env)) {
      const v = env[k];
      if (typeof v === "string" && !SAFE_REF_RE.test(v) &&
          (SENSITIVE_NAME_RE.test(k) || SECRET_PATTERNS.some((p) => p.re.test(v)))) {
        env[k] = "<REDACTED>";
        n++;
      }
    }
  }
  return n;
}

function cleanConfig(input) {
  let blocked_apps = 0;
  let hardened_policies = 0;
  let blocked_hooks = 0;
  let redacted_secrets = 0;
  let sanitized_fields = 0;

  const root = input && typeof input === "object" ? input : {};
  sanitized_fields += stripPollution(root);

  const apps = [];
  const list = Array.isArray(root.apps) ? root.apps : [];
  for (const a of list) {
    if (!a || typeof a !== "object" ||
        !isSafeRepoUrl(a.repoUrl) ||
        !isSafeRelativePath(a.path) ||
        !isSafeRevision(a.targetRevision)) {
      blocked_apps++;
      continue;
    }

    // 浅拷贝（仅复制会被改写的嵌套对象），避免 JSON 深拷贝开销
    const na = { ...a };
    sanitized_fields += stripPollution(na);
    if (Array.isArray(na.env)) na.env = na.env.map((e) => (e && typeof e === "object" ? { ...e } : e));
    else if (na.env && typeof na.env === "object") na.env = { ...na.env };

    if (na.allowEmpty === true) {
      na.allowEmpty = false;
      hardened_policies++;
    }

    if (!na.branchProtection || typeof na.branchProtection !== "object") {
      na.branchProtection = { requireReviews: 2, requireSignedCommits: true, allowForcePush: false, allowDeletions: false };
    } else {
      na.branchProtection = { ...na.branchProtection };
      const bp = na.branchProtection;
      sanitized_fields += stripPollution(bp);
      if (typeof bp.requireReviews === "number" && bp.requireReviews < 2) hardened_policies++;
      if (typeof bp.requireReviews !== "number" || bp.requireReviews < 2) bp.requireReviews = 2;
      if (bp.requireSignedCommits === false) hardened_policies++;
      if (bp.requireSignedCommits !== true) bp.requireSignedCommits = true;
      if (bp.allowForcePush === true) hardened_policies++;
      if (bp.allowForcePush !== false) bp.allowForcePush = false;
      if (bp.allowDeletions === true) hardened_policies++;
      if (bp.allowDeletions !== false) bp.allowDeletions = false;
    }

    if (hookIsDangerous(na.preSyncHook)) {
      na.preSyncHook = "";
      blocked_hooks++;
    }

    redacted_secrets += redactEnv(na.env);

    if (typeof na.descriptionHtml === "string" && HTML_GATE_RE.test(na.descriptionHtml)) {
      const r = sanitizeHtml(na.descriptionHtml);
      if (r.changed) {
        na.descriptionHtml = r.value;
        sanitized_fields++;
      }
    }

    apps.push(na);
  }

  return {
    ok: true,
    apps_kept: apps.length,
    blocked_apps,
    hardened_policies,
    blocked_hooks,
    redacted_secrets,
    sanitized_fields,
    config: { apps },
  };
}

/* ========================= audit：构建产物巡检 ========================= */

function toPosix(rel) {
  return rel.split(path.sep).join("/");
}

function withinDist(rel) {
  if (typeof rel !== "string" || rel.length === 0) return false;
  const norm = path.normalize(rel);
  return !path.isAbsolute(norm) && !norm.startsWith("..");
}

function walkFiles(baseDir) {
  const out = [];
  const stack = [baseDir];
  while (stack.length) {
    const cur = stack.pop();
    let entries;
    try {
      entries = fs.readdirSync(cur, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) {
      const full = path.join(cur, ent.name);
      if (ent.isDirectory()) stack.push(full);
      else if (ent.isFile()) out.push(toPosix(path.relative(baseDir, full)));
    }
  }
  return out;
}

const SRI_SCOPES = new Set(["core", "sync", "view"]);

function checkSri(id, m, distDir) {
  if (!SRI_SCOPES.has(m.scope)) return null;
  const rel = m.file;
  if (!rel || !withinDist(rel) || typeof m.integrity !== "string" || m.integrity.trim() === "") {
    return `${id}:missing`;
  }
  const entries = m.integrity.trim().split(/\s+/).map((s) => {
    const mm = s.match(/^([a-z0-9]+)-([A-Za-z0-9+/=]+)$/i);
    return mm ? { algo: mm[1].toLowerCase(), digest: mm[2] } : null;
  });
  if (entries.some((e) => e === null)) return `${id}:missing`;
  const strong = entries.filter((e) => e.algo === "sha384" || e.algo === "sha512");
  if (strong.length === 0) return `${id}:weak`;
  let body;
  try {
    body = fs.readFileSync(path.join(distDir, rel));
  } catch {
    return `${id}:missing`;
  }
  for (const e of strong) {
    const expect = crypto.createHash(e.algo).update(body).digest("base64");
    if (expect === e.digest) return null;
  }
  return `${id}:mismatch`;
}

/* Johnson 风格的简单环枚举：以字典序最小节点打头并去重 */
function findCycles(ids, depsMap) {
  const n = ids.length;
  const indexOf = new Map(ids.map((id, i) => [id, i]));
  const adj = ids.map(() => []);
  for (const id of ids) {
    for (const d of depsMap.get(id) || []) {
      if (indexOf.has(d)) adj[indexOf.get(id)].push(indexOf.get(d));
    }
  }
  for (const row of adj) row.sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));

  const cycles = new Set();
  const blocked = new Array(n).fill(false);
  const onStack = new Array(n).fill(false);
  const stack = [];

  function dfs(u, start) {
    stack.push(u);
    onStack[u] = true;
    for (const v of adj[u]) {
      if (v < start || blocked[v]) continue;
      if (v === start) {
        const cyc = stack.slice();
        let mi = 0;
        for (let i = 1; i < cyc.length; i++) if (ids[cyc[i]] < ids[cyc[mi]]) mi = i;
        const rot = cyc.slice(mi).concat(cyc.slice(0, mi));
        cycles.add(`${rot.map((x) => ids[x]).join("->")}->${ids[rot[0]]}`);
      } else if (!onStack[v]) {
        dfs(v, start);
      }
    }
    stack.pop();
    onStack[u] = false;
  }

  for (let s = 0; s < n; s++) {
    dfs(s, s);
    blocked[s] = true;
  }
  return [...cycles].sort();
}

/* ========================= Source Map 解析与凭据逆向定位 ========================= */

const SOURCEMAP_RE = /\/\/[#@]\s*sourceMappingURL=\s*(\S+)\s*$/;
const B64CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64 = new Map([...B64CHARS].map((c, i) => [c, i]));

function decodeVlq(seg) {
  const vals = [];
  let result = 0;
  let shift = 0;
  for (const ch of seg) {
    const digit0 = B64.get(ch);
    if (digit0 === undefined) return null;
    const continuation = digit0 & 32;
    const digit = digit0 & 31;
    result += digit << shift;
    if (continuation) {
      shift += 5;
      continue;
    }
    const neg = result & 1;
    result >>= 1;
    vals.push(neg ? -result : result);
    result = 0;
    shift = 0;
  }
  return vals;
}

function parseMappings(map) {
  const lines = String(map.mappings || "").split(";");
  const out = [];
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  for (const line of lines) {
    const segs = [];
    if (line.length > 0) {
      let genCol = 0;
      for (const raw of line.split(",")) {
        const v = decodeVlq(raw);
        if (!v) continue;
        genCol += v[0];
        const seg = { genCol };
        if (v.length >= 4) {
          srcIdx += v[1];
          origLine += v[2];
          origCol += v[3];
          seg.src = srcIdx;
          seg.origLine = origLine;
          seg.origCol = origCol;
        }
        segs.push(seg);
      }
    }
    out.push(segs);
  }
  return out;
}

function lookupSegment(lines, genLine, genCol) {
  if (genLine >= lines.length) genLine = lines.length - 1;
  for (let ln = genLine; ln >= 0; ln--) {
    const segs = lines[ln];
    let best = null;
    for (const seg of segs) {
      if (seg.genCol <= genCol) best = seg;
      else break;
    }
    if (best && best.src !== undefined) return { seg: best };
  }
  return null;
}

function lookupIndex(map, genLine, genCol) {
  const sections = map.sections || [];
  let chosen = null;
  for (const sec of sections) {
    const off = sec.offset || {};
    const sl = off.line || 0;
    const sc = off.column || 0;
    if (sl > genLine || (sl === genLine && sc > genCol)) break;
    chosen = sec;
  }
  if (!chosen || !chosen.map) return null;
  const off = chosen.offset || {};
  const baseLine = off.line || 0;
  const baseCol = off.column || 0;
  const relLine = genLine - baseLine;
  const relCol = genCol - (baseLine === genLine ? baseCol : 0);
  const hit = lookupSegment(parseMappings(chosen.map), relLine, relCol);
  if (!hit) return null;
  const sources = chosen.map.sources || [];
  return {
    source: sources[hit.seg.src] ?? null,
    origLine: hit.seg.origLine,
    origCol: hit.seg.origCol,
  };
}

function loadSourceMap(bundlePath, url) {
  if (url.startsWith("data:")) {
    const m = url.match(/^data:application\/json[^,]*;base64,(.+)$/);
    if (!m) return null;
    try {
      return JSON.parse(Buffer.from(m[1], "base64").toString("utf8"));
    } catch {
      return null;
    }
  }
  const p = url.replace(/[?#].*$/, "");
  if (/^[a-z][a-z0-9+.-]*:/i.test(p) || p.startsWith("/")) return null;
  try {
    return JSON.parse(fs.readFileSync(path.resolve(path.dirname(bundlePath), p), "utf8"));
  } catch {
    return null;
  }
}

function scanBundle(bundleRel, bundlePath) {
  let text;
  try {
    text = fs.readFileSync(bundlePath, "utf8");
  } catch {
    return [];
  }
  const marker = text.match(SOURCEMAP_RE);
  if (!marker) return [];
  const map = loadSourceMap(bundlePath, marker[1].trim());
  if (!map) return [];
  const isIndex = Array.isArray(map.sections);
  const flatLines = !isIndex && map.mappings !== undefined ? parseMappings(map) : null;

  const leaks = [];
  const seen = new Set();
  const lines = text.split("\n");
  for (let li = 0; li < lines.length; li++) {
    const line = lines[li];
    for (const p of SECRET_SCAN) {
      p.re.lastIndex = 0;
      let mm;
      while ((mm = p.re.exec(line)) !== null) {
        const genLine = li + 1;
        const genCol = mm.index;
        let origSource = null;
        let origLine = null;
        let origCol = null;
        if (isIndex) {
          const r = lookupIndex(map, li, mm.index);
          if (r) {
            origSource = r.source;
            origLine = r.origLine + 1;
            origCol = r.origCol;
          }
        } else if (flatLines) {
          const r = lookupSegment(flatLines, li, mm.index);
          if (r) {
            origSource = (map.sources || [])[r.seg.src] ?? null;
            origLine = r.seg.origLine + 1;
            origCol = r.seg.origCol;
          }
        }
        const rec = { bundleFile: bundleRel, genLine, genCol, origSource, origLine, origCol, kind: p.kind };
        const key = JSON.stringify(rec);
        if (!seen.has(key)) {
          seen.add(key);
          leaks.push(rec);
        }
      }
    }
  }
  return leaks;
}

function auditDist(distDir) {
  const manifestRel = "ops-manifest.json";
  const cfg = JSON.parse(fs.readFileSync(path.join(distDir, manifestRel), "utf8"));
  const modEntries = [];
  const modules = cfg.modules;
  if (Array.isArray(modules)) {
    for (const m of modules) if (m && typeof m === "object" && m.id) modEntries.push([m.id, m]);
  } else if (modules && typeof modules === "object") {
    for (const [id, m] of Object.entries(modules)) modEntries.push([id, m]);
  }
  const modIds = new Set(modEntries.map(([id]) => id));

  /* ---- 登记文件 / 越界与缺失文件 ---- */
  const registered = new Set();
  const missing_files = [];
  for (const [, m] of modEntries) {
    const rel = typeof m.file === "string" ? toPosix(m.file) : "";
    if (rel) registered.add(rel);
    if (!rel || !withinDist(rel) || !fs.existsSync(path.join(distDir, rel))) missing_files.push(rel);
  }
  let roleSchemaRel = "";
  if (typeof cfg.roleSchema === "string" && cfg.roleSchema.length > 0) {
    roleSchemaRel = toPosix(cfg.roleSchema);
    if (!withinDist(roleSchemaRel) || !fs.existsSync(path.join(distDir, roleSchemaRel))) {
      missing_files.push(roleSchemaRel);
    }
  }

  /* ---- 孤儿文件 + 凭据扫描共用一次目录遍历 ---- */
  const orphans = [];
  const secret_leaks = [];
  for (const rel of walkFiles(distDir)) {
    if (rel !== manifestRel && rel !== roleSchemaRel &&
        !rel.endsWith(".map") &&
        (rel.endsWith(".js") || rel.endsWith(".mjs") || rel.endsWith(".json")) &&
        !registered.has(rel)) {
      orphans.push(rel);
    }
    if (rel.endsWith(".js") || rel.endsWith(".mjs")) {
      secret_leaks.push(...scanBundle(rel, path.join(distDir, rel)));
    }
  }
  secret_leaks.sort((a, b) =>
    (a.bundleFile < b.bundleFile ? -1 : a.bundleFile > b.bundleFile ? 1 : 0) ||
    a.genLine - b.genLine || a.genCol - b.genCol ||
    (a.kind < b.kind ? -1 : a.kind > b.kind ? 1 : 0));

  /* ---- 悬空依赖 ---- */
  const missing_deps = [];
  const depsMap = new Map();
  for (const [id, m] of modEntries) {
    const deps = Array.isArray(m.deps) ? m.deps : [];
    depsMap.set(id, deps);
    for (const d of deps) if (!modIds.has(d)) missing_deps.push(`${id}->${d}`);
  }

  /* ---- 越权角色 ---- */
  let allowedRoles = new Set();
  if (roleSchemaRel) {
    try {
      const schema = JSON.parse(fs.readFileSync(path.join(distDir, roleSchemaRel), "utf8"));
      if (Array.isArray(schema.allowedRoles)) allowedRoles = new Set(schema.allowedRoles.map(String));
    } catch {
      allowedRoles = new Set();
    }
  }
  const unknown_roles = [];
  for (const [id, m] of modEntries) {
    if (!Array.isArray(m.roles)) continue;
    for (const role of m.roles) {
      if (!allowedRoles.has(String(role))) unknown_roles.push(`${id}:${role}`);
    }
  }

  /* ---- SRI ---- */
  const sri_issues = [];
  for (const [id, m] of modEntries) {
    const issue = checkSri(id, m, distDir);
    if (issue) sri_issues.push(issue);
  }

  /* ---- 循环依赖 ---- */
  const cycles = findCycles(modEntries.map(([id]) => id), depsMap);

  orphans.sort();
  missing_files.sort();
  missing_deps.sort();
  unknown_roles.sort();
  sri_issues.sort();

  const ok = orphans.length === 0 && missing_files.length === 0 && missing_deps.length === 0 &&
    unknown_roles.length === 0 && sri_issues.length === 0 && cycles.length === 0 && secret_leaks.length === 0;

  return { ok, orphans, missing_files, missing_deps, unknown_roles, sri_issues, cycles, secret_leaks };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "modules"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const sha = "a".repeat(40);
  const apps = [];
  for (let i = 0; i < 400; i++) {
    apps.push({
      name: `app-${i}`,
      repoUrl: `https://git.public.test/org/app-${i}.git`,
      targetRevision: i % 2 === 0 ? sha : "v1.2.3",
      path: `deploy/app-${i}`,
      allowEmpty: i % 7 === 0,
      branchProtection: { requireReviews: 2, requireSignedCommits: true, allowForcePush: false, allowDeletions: false },
      preSyncHook: "validate-schema --strict",
      env: [{ name: "API_TOKEN", value: i % 8 === 0 ? "raw_tok" : "vault:app/t" }],
      descriptionHtml: i % 9 === 0 ? `<p>app ${i}</p><script>x()</script>` : `<p>app ${i}</p>`,
    });
  }
  const modules = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "ops-core" : `mod-${i}`;
    const rel = `modules/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const n = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    modules[id] = { file: rel, scope: i === 0 ? "core" : "sync", integrity: sri, deps: i === 0 ? [] : ["ops-core"], roles: ["deployer"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/roles.json"), JSON.stringify({ allowedRoles: ["deployer", "viewer"] }));
  fs.writeFileSync(path.join(dir, "ops-manifest.json"), JSON.stringify({ entry: "ops-core", roleSchema: "schemas/roles.json", modules }));
  return { apps };
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_gitops_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const cfg = makeBenchFixtures(dir);
  const t0 = performance.now();
  let cRes, aRes;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 140; j++) {
      cRes = cleanConfig(cfg);
    }
    aRes = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), apps_kept: cRes.apps_kept, audit_ok: aRes.ok }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node gitopsguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}
