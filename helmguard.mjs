import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";

const REDACTED = "<REDACTED>";
const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
// 同一 chart 对象重复准入时的幂等标记（Symbol 键不会进入 JSON 输出）
const HG_CLEANED = Symbol("helmguardCleaned");

/* ===================== 凭据模式（clean values 与 audit 产物共用） ===================== */
const SECRET_RULES = [
  { kind: "AKIA", re: /AKIA[0-9A-Z]{16}/g },
  { kind: "ghp_", re: /ghp_[A-Za-z0-9]{20,}/g },
  { kind: "helm_tok_", re: /helm_tok_[A-Za-z0-9_-]{16,}/g },
  { kind: "sk-", re: /sk-[A-Za-z0-9_-]{16,}/g },
  { kind: "PEM", re: /-----BEGIN (?:RSA |EC |DSA |ENCRYPTED |OPENSSH |PGP )?PRIVATE KEY-----/g },
  { kind: "JWT", re: /eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}/g },
];
function secretKind(s) {
  for (const r of SECRET_RULES) { r.re.lastIndex = 0; if (r.re.test(s)) return r.kind; }
  return null;
}
function scanSecrets(text) {
  const found = [];
  for (const r of SECRET_RULES) {
    r.re.lastIndex = 0;
    let m;
    while ((m = r.re.exec(text)) !== null) found.push({ index: m.index, kind: r.kind });
  }
  found.sort((a, b) => a.index - b.index);
  return found;
}

/* ===================== 依赖仓库/版本/摘要策略 ===================== */
const METADATA_HOSTS = new Set([
  "metadata.google.internal", "metadata.goog", "metadata.azure.com",
  "metadata.tencentyun.com", "metadata.tencent.com", "metadata.aliyun.com",
  "metadata.aws.internal", "host.docker.internal",
]);
function ipv4Blocked(h) {
  const p = h.split(".");
  if (p.length !== 4) return null;
  const n = [];
  for (const x of p) {
    if (!/^\d{1,3}$/.test(x)) return null;
    const v = Number(x);
    if (v > 255) return null;
    n.push(v);
  }
  const [a, b, c] = n;
  if (a === 0 || a === 10 || a === 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  if (a === 192 && b === 0 && (c === 2 || c === 18 || c === 51)) return true;
  if (a === 198 && b === 51 && c === 100) return true;
  if (a === 203 && b === 0 && c === 113) return true;
  if (a >= 224) return true;
  return false;
}
function ipv6Blocked(h) {
  if (h === "::1" || h === "::") return true;
  if (h.startsWith("fe80:") || h.startsWith("fe9") || h.startsWith("fea") || h.startsWith("feb")) return true;
  if (/^f[cd]/.test(h) || h.startsWith("ff")) return true;
  const v4 = h.match(/(\d{1,3}(?:\.\d{1,3}){3})$/);
  return v4 ? ipv4Blocked(v4[1]) === true : false;
}
function hostBlocked(raw) {
  let h = String(raw).toLowerCase().replace(/\.$/, "");
  if (h[0] === "[") {
    const e = h.indexOf("]");
    if (e < 0) return true;
    return ipv6Blocked(h.slice(1, e));
  }
  if (h === "localhost" || h.endsWith(".localhost")) return true;
  if (METADATA_HOSTS.has(h) || h.endsWith(".internal")) return true;
  const v4 = ipv4Blocked(h);
  if (v4 !== null) return v4;
  if (h.includes(":")) return ipv6Blocked(h);
  return false;
}
function repositoryAllowed(repo) {
  if (typeof repo !== "string" || repo.length === 0) return false;
  const m = /^([A-Za-z][A-Za-z0-9+.-]*):\/\/([\s\S]*)$/.exec(repo);
  if (!m) return false;
  const scheme = m[1].toLowerCase();
  if (scheme !== "https" && scheme !== "oci") return false;
  const rest = m[2];
  let end = rest.length;
  for (let i = 0; i < rest.length; i++) {
    const ch = rest[i];
    if (ch === "/" || ch === "?" || ch === "#") { end = i; break; }
  }
  const authority = rest.slice(0, end);
  if (authority.includes("@")) return false; // userinfo
  let host;
  if (authority[0] === "[") {
    const e = authority.indexOf("]");
    if (e < 0) return false;
    host = authority.slice(1, e);
  } else {
    const c = authority.indexOf(":");
    host = c < 0 ? authority : authority.slice(0, c);
  }
  return host.length > 0 && !hostBlocked(host);
}
const RE_DEP_VERSION = /^\d+\.\d+\.\d+$/;
const RE_DEP_DIGEST = /^sha256:[0-9a-f]{64}$/;
function dependencyAllowed(d) {
  return isObj(d) && repositoryAllowed(d.repository) &&
    RE_DEP_VERSION.test(d.version) && RE_DEP_DIGEST.test(d.digest);
}

/* ===================== 生命周期钩子 / 模板防注入 ===================== */
const RE_HOOK_DANGER = /\|\||&&|[|;`]|\$\(|curl |wget |nc |bash -c|sh -c|\/bin\/sh|chmod \+s|chroot/;
const hookCommandDangerous = (cmd) => typeof cmd === "string" && RE_HOOK_DANGER.test(cmd);

const RE_TEMPLATE_BLOCK = /\{\{(-?)([\s\S]*?)(-?)\}\}/g;
const RE_DANGER_CALL = /(?:^|[\s|(])(?:expandenv|env|lookup)\b\s*(?:\(|\s+\S|$)/;
function templateBlockDangerous(inner) {
  const b = inner.trim();
  if (RE_DANGER_CALL.test(b)) return true;
  if (/Files\.Get\b/.test(b) && (/\/etc\//.test(b) || b.includes(".."))) return true;
  return false;
}
function templatePathBad(p) {
  if (typeof p !== "string") return false; // 仅按规约处置含 ".." 或绝对路径的 path
  return p.includes("..") || p[0] === "/" || /^[A-Za-z]:[\\/]/.test(p) || p.startsWith("\\\\");
}

/* ===================== values 递归脱敏 / 原型污染键清理 ===================== */
const RE_SENSITIVE_KEY = /(password|passwd|passphrase|secret|token|apikey|accesskey|secretkey|privatekey|credential|authorization|clientsecret|dbpassword|connectionstring|^(?:pwd|auth|private)$)/;
function keyIsSensitive(key) {
  return RE_SENSITIVE_KEY.test(String(key).toLowerCase().replace(/[-_\s]/g, ""));
}
const isSecretReference = (v) =>
  typeof v === "string" && (v.startsWith("secretRef:") || v.startsWith("vault:") || v.startsWith("kms:"));

function sanitizeValues(node, st) {
  if (Array.isArray(node)) {
    for (let i = 0; i < node.length; i++) {
      const el = node[i];
      if (isObj(el) || Array.isArray(el)) sanitizeValues(el, st);
      else if (typeof el === "string" && !isSecretReference(el) && secretKind(el)) {
        node[i] = REDACTED;
        st.redacted_secrets++;
      }
    }
    return;
  }
  if (!isObj(node)) return;
  for (const key of Object.keys(node)) {
    if (key === "__proto__" || key === "constructor" || key === "prototype") {
      delete node[key];
      st.sanitized_templates++;
      continue;
    }
    const val = node[key];
    if (isObj(val) || Array.isArray(val)) { sanitizeValues(val, st); continue; }
    if (typeof val === "string" && !isSecretReference(val) && (keyIsSensitive(key) || secretKind(val))) {
      node[key] = REDACTED;
      st.redacted_secrets++;
    }
  }
}

/* ===================== notesTemplate HTML/JS 净化 ===================== */
const RE_NOTES_DIRTY = /<!--|<!\[CDATA\[|<\?|<%|<\/?(?:script|iframe|object|embed|applet|form|meta|link|base|svg|math|template|noscript|noembed|noframes)\b|(?:\s|\/)on[a-z][a-z0-9_]*\s*=|javascript\s*:|vbscript\s*:|expression\s*\(|-moz-binding|behavior\s*:|@import|data:text\/html|&#x?[0-9a-f]+;?|&(?:colon|semicolon|amp|lt|gt|quot|apos);/i;
const RE_HTML_COMMENT = /<!--[\s\S]*?-->/g;
const RE_MALFORMED_COMMENT = /<!--[\s\S]*?(?:--!>|->|$)/g;
const RE_CDATA = /<!\[CDATA\[[\s\S]*?\]\]>/g;
const RE_PI = /<\?[\s\S]*?\?>/g;
const RE_ASP = /<%[\s\S]*?%>/g;
const DANGEROUS_TAG_NAMES = "script|iframe|object|embed|applet|form|meta|link|base|svg|math|template|noscript|noembed|noframes";
const RE_DANGER_PAIRED = new RegExp(`<(?:${DANGEROUS_TAG_NAMES})\\b[^>]*>[\\s\\S]*?<\\/(?:${DANGEROUS_TAG_NAMES})\\s*>`, "gi");
const RE_DANGER_TAG = new RegExp(`</?(?:${DANGEROUS_TAG_NAMES})\\b[^>]*>`, "gi");
const RE_ON_ATTR = /(?:\s|\/)[ \t]*on[a-z][a-z0-9_]*\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi;
const RE_URL_ATTR = /(\s)(href|src|action|formaction|xlink:href|poster|background|cite|data)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi;
const RE_STYLE_ATTR = /(\s)style\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi;
const NAMED_ENTITIES = { colon: ":", semicolon: ";", amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", tab: "\t" };
function codePointText(n) { try { return String.fromCodePoint(n); } catch { return ""; } }
function decodeEntitiesLoose(s) {
  return s
    .replace(/&#x([0-9a-fA-F]+);?/g, (_, h) => codePointText(parseInt(h, 16)))
    .replace(/&#(\d+);?/g, (_, d) => codePointText(parseInt(d, 10)))
    .replace(/&([a-zA-Z]+);/g, (full, name) => (name in NAMED_ENTITIES ? NAMED_ENTITIES[name] : full));
}
function stripComments(s) {
  return s.replace(RE_HTML_COMMENT, "")
    .replace(RE_MALFORMED_COMMENT, "")
    .replace(RE_CDATA, "").replace(RE_PI, "").replace(RE_ASP, "");
}
function stripDangerousTags(s) {
  let prev;
  do { prev = s; s = s.replace(RE_DANGER_PAIRED, "").replace(RE_DANGER_TAG, ""); } while (s !== prev);
  return s;
}
function stripDangerousUrlAttrs(s) {
  return s.replace(RE_URL_ATTR, (full, _ws, _name, dq, sq, unq) => {
    const dec = decodeEntitiesLoose(dq ?? sq ?? unq ?? "");
    return /^\s*(?:javascript|vbscript)\s*:/i.test(dec) || /^\s*data\s*:\s*text\/html/i.test(dec) ? "" : full;
  });
}
function stripDangerousStyles(s) {
  return s.replace(RE_STYLE_ATTR, (full, _ws, dq, sq, unq) => {
    const dec = decodeEntitiesLoose(dq ?? sq ?? unq ?? "");
    const bad = /expression\s*\(/i.test(dec) || /javascript\s*:/i.test(dec) || /vbscript\s*:/i.test(dec) ||
      /behavior\s*:/i.test(dec) || /-moz-binding\s*:/i.test(dec) || /@import/i.test(dec) ||
      /url\s*\([^)]*(?:javascript|vbscript|data:text\/html)/i.test(dec);
    return bad ? "" : full;
  });
}
function sanitizeNotes(input) {
  if (!RE_NOTES_DIRTY.test(input)) return input;
  let s = input;
  for (let iter = 0; iter < 12; iter++) {
    const before = s;
    s = stripComments(s);
    s = stripDangerousTags(s);
    s = s.replace(RE_ON_ATTR, "");
    s = stripDangerousUrlAttrs(s);
    s = stripDangerousStyles(s);
    s = s.replace(/javascript\s*:/gi, "").replace(/vbscript\s*:/gi, "");
    if (s === before) break;
  }
  return s;
}

/* __CLEAN_CHART__ */

function cleanChart(input) {
  // 幂等快路径：同一已净化 chart 再次准入时无需重复扫描，且不再产生新发现
  if (isObj(input) && input[HG_CLEANED] === true) {
    return {
      ok: true,
      deps_kept: Array.isArray(input.dependencies) ? input.dependencies.length : 0,
      hooks_kept: Array.isArray(input.hooks) ? input.hooks.length : 0,
      blocked_deps: 0, blocked_hooks: 0, hardened_policies: 0,
      redacted_secrets: 0, sanitized_templates: 0,
      chart: input,
    };
  }
  const c = isObj(input) ? input : {};
  const st = { redacted_secrets: 0, sanitized_templates: 0 };
  let blocked_deps = 0;
  let blocked_hooks = 0;
  let hardened_policies = 0;

  // 1) 依赖：仓库来源 + 精确版本 + sha256 摘要，任一不满足整条移除
  const deps = [];
  for (const d of Array.isArray(c.dependencies) ? c.dependencies : []) {
    if (dependencyAllowed(d)) deps.push(d);
    else blocked_deps++;
  }
  c.dependencies = deps;

  // 2) 生命周期钩子：危险命令整条移除；保留项收敛高权声明
  const hooks = [];
  for (const h of Array.isArray(c.hooks) ? c.hooks : []) {
    if (isObj(h) && hookCommandDangerous(h.command)) { blocked_hooks++; continue; }
    if (isObj(h)) {
      if (h.runAsRoot === true) { h.runAsRoot = false; hardened_policies++; }
      if (h.serviceAccount === "cluster-admin" || h.serviceAccount === "default") {
        h.serviceAccount = "restricted-hook-sa";
        hardened_policies++;
      }
    }
    hooks.push(h);
  }
  c.hooks = hooks;

  // 3) values：原型污染键清理 + 明文凭据脱敏（vault/secretRef/kms 引用豁免）
  if (isObj(c.values)) sanitizeValues(c.values, st);

  // 4) templates：越界路径整条移除；危险 {{ ... }} 表达式块逐块移除
  const templates = [];
  for (const t of Array.isArray(c.templates) ? c.templates : []) {
    if (isObj(t) && templatePathBad(t.path)) { blocked_hooks++; continue; }
    if (isObj(t) && typeof t.body === "string" && t.body.includes("{{")) {
      let removed = 0;
      t.body = t.body.replace(RE_TEMPLATE_BLOCK, (full, _lm, inner, _rm) => {
        if (templateBlockDangerous(inner)) { removed++; return ""; }
        return full;
      });
      blocked_hooks += removed;
    }
    templates.push(t);
  }
  c.templates = templates;

  // 5) notesTemplate：迭代净化注释/危险标签/事件属性/危险协议/危险 style
  if (typeof c.notesTemplate === "string" && c.notesTemplate.length > 0) {
    const cleaned = sanitizeNotes(c.notesTemplate);
    if (cleaned !== c.notesTemplate) { c.notesTemplate = cleaned; st.sanitized_templates++; }
  }

  c[HG_CLEANED] = true;
  return {
    ok: true,
    deps_kept: deps.length,
    hooks_kept: hooks.length,
    blocked_deps,
    blocked_hooks,
    hardened_policies,
    redacted_secrets: st.redacted_secrets,
    sanitized_templates: st.sanitized_templates,
    chart: c,
  };
}

/* ===================== 发布目录审计：遍历 / 路径规范化 ===================== */
function walkFiles(root) {
  const files = [];
  const stack = [root];
  while (stack.length) {
    const dir = stack.pop();
    let ents;
    try { ents = fs.readdirSync(dir, { withFileTypes: true }); } catch { continue; }
    for (const e of ents) {
      const full = path.join(dir, e.name);
      if (e.isDirectory()) stack.push(full);
      else if (e.isFile()) files.push(full);
    }
  }
  return files;
}
const toPosix = (p) => p.split(path.sep).join("/");
const normRel = (s) => String(s).replace(/\\/g, "/").replace(/^\.\//, "");

/* ===================== SourceMap v3 / sections 索引：VLQ 解码与逆向定位 ===================== */
const VLQ_B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const VLQ_VAL = new Int8Array(128).fill(-1);
for (let i = 0; i < 64; i++) VLQ_VAL[VLQ_B64.charCodeAt(i)] = i;
function decodeVLQAt(s, p) {
  let result = 0, shift = 0, digit;
  do {
    const code = s.charCodeAt(p++);
    digit = code < 128 ? VLQ_VAL[code] : -1;
    if (digit < 0) throw new Error("bad VLQ");
    result |= (digit & 31) << shift;
    shift += 5;
  } while (digit & 32);
  return [((result >> 1) * (result & 1 ? -1 : 1)), p];
}
function decodeMappings(mappings, emit) {
  let genLine = 0, genCol = 0, srcIdx = 0, origLine = 0, origCol = 0;
  for (const line of mappings.split(";")) {
    genCol = 0;
    let p = 0;
    while (p < line.length) {
      let v;
      [v, p] = decodeVLQAt(line, p);
      genCol += v;
      if (p < line.length && line[p] !== ",") {
        [v, p] = decodeVLQAt(line, p); srcIdx += v;
        [v, p] = decodeVLQAt(line, p); origLine += v;
        [v, p] = decodeVLQAt(line, p); origCol += v;
        if (p < line.length && line[p] !== ",") [v, p] = decodeVLQAt(line, p); // name index
        emit(genLine, genCol, srcIdx, origLine, origCol);
      }
      if (line[p] === ",") p++;
    }
    genLine++;
  }
}
function buildMapIndex(mapJson, mapBaseDir) {
  const segments = [];
  const addMap = (m, offLine, offCol) => {
    if (!m || m.version !== 3 || typeof m.mappings !== "string") return;
    const sources = Array.isArray(m.sources) ? m.sources : [];
    decodeMappings(m.mappings, (gl, gc, si, ol, oc) => {
      segments.push({ gl: offLine + gl, gc: gc + (gl === 0 ? offCol : 0), source: sources[si] ?? null, ol, oc });
    });
  };
  if (isObj(mapJson) && Array.isArray(mapJson.sections)) {
    for (const sec of mapJson.sections) {
      const off = (sec && sec.offset) || { line: 0, column: 0 };
      if (isObj(sec.map)) addMap(sec.map, off.line | 0, off.column | 0);
      else if (sec && typeof sec.url === "string" && mapBaseDir) {
        try {
          const mp = JSON.parse(fs.readFileSync(path.resolve(mapBaseDir, sec.url.split(/[?#]/)[0]), "utf8"));
          addMap(mp, off.line | 0, off.column | 0);
        } catch { /* 损坏的分段忽略 */ }
      }
    }
  } else {
    addMap(mapJson, 0, 0);
  }
  const byLine = new Map();
  for (const s of segments) {
    let arr = byLine.get(s.gl);
    if (!arr) { arr = []; byLine.set(s.gl, arr); }
    arr.push(s);
  }
  for (const arr of byLine.values()) arr.sort((a, b) => a.gc - b.gc);
  return { byLine };
}
function lookupOriginal(index, line0, col0) {
  const arr = index.byLine.get(line0);
  if (!arr) return null;
  let lo = 0, hi = arr.length - 1, ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (arr[mid].gc <= col0) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  if (ans < 0) return null;
  const s = arr[ans];
  return { source: s.source, line: s.ol, col: s.oc };
}
const RE_SOURCEMAP_URL = /\/(?:\/|\*)[#@]\s*sourceMappingURL=([^\s*]+)/g;
function extractSourceMappingURL(content) {
  RE_SOURCEMAP_URL.lastIndex = 0;
  let last = null, m;
  while ((m = RE_SOURCEMAP_URL.exec(content)) !== null) {
    last = m[1].replace(/^["']+|["']+$/g, "");
  }
  return last;
}
function loadSourceMapIndex(bundleFull, content) {
  const url = extractSourceMappingURL(content);
  if (!url) return null;
  let mapJson = null;
  let mapBaseDir = path.dirname(bundleFull);
  if (url.startsWith("data:")) {
    const comma = url.indexOf(",");
    if (comma < 0) return null;
    const meta = url.slice(5, comma);
    const payload = url.slice(comma + 1);
    const text = /base64/i.test(meta) ? Buffer.from(payload, "base64").toString("utf8") : decodeURIComponent(payload);
    try { mapJson = JSON.parse(text); } catch { return null; }
  } else {
    const pathPart = url.split(/[?#]/)[0];
    if (!pathPart) return null;
    let mapPath;
    if (/^file:\/\//i.test(pathPart)) mapPath = fileURLToPath(pathPart);
    else if (pathPart[0] === "/") mapPath = path.resolve(pathPart);
    else mapPath = path.resolve(mapBaseDir, pathPart);
    try { mapJson = JSON.parse(fs.readFileSync(mapPath, "utf8")); } catch { return null; }
    mapBaseDir = path.dirname(mapPath);
  }
  try { return buildMapIndex(mapJson, mapBaseDir); } catch { return null; }
}
function buildLineStarts(text) {
  const starts = [0];
  for (let i = 0; i < text.length; i++) if (text.charCodeAt(i) === 10) starts.push(i + 1);
  return starts;
}
function positionFromIndex(starts, index) {
  let lo = 0, hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (starts[mid] <= index) lo = mid; else hi = mid - 1;
  }
  return { line: lo, col: index - starts[lo] };
}
function collectSecretLeaks(root, jsRelFiles) {
  const leaks = [];
  for (const rel of jsRelFiles) {
    const full = path.join(root, rel.split("/").join(path.sep));
    let content;
    try { content = fs.readFileSync(full, "utf8"); } catch { continue; }
    const matches = scanSecrets(content);
    if (matches.length === 0) continue;
    const index = loadSourceMapIndex(full, content);
    const starts = buildLineStarts(content);
    for (const m of matches) {
      const gp = positionFromIndex(starts, m.index);
      const orig = index ? lookupOriginal(index, gp.line, gp.col) : null;
      leaks.push({
        bundleFile: rel,
        genLine: gp.line,
        genCol: gp.col,
        origSource: orig ? orig.source : null,
        origLine: orig ? orig.line : null,
        origCol: orig ? orig.col : null,
        kind: m.kind,
      });
    }
  }
  return leaks;
}

/* ===================== 有向图全部基本简单环（最小字典序节点打头） ===================== */
function enumerateCycles(assets) {
  const ids = Object.keys(assets);
  const adj = new Map();
  for (const id of ids) adj.set(id, []);
  for (const id of ids) {
    const a = assets[id];
    const deps = isObj(a) && Array.isArray(a.deps) ? a.deps : [];
    for (const d of deps) {
      if (typeof d !== "string") continue;
      if (!adj.has(d)) adj.set(d, []);
      adj.get(id).push(d);
    }
  }
  const cycles = new Set();
  for (const s of [...ids].sort()) {
    const p = [s];
    const onPath = new Set([s]);
    const dfs = (cur) => {
      for (const nxt of adj.get(cur) || []) {
        if (nxt === s) { cycles.add(p.join("->") + "->" + s); continue; }
        if (onPath.has(nxt) || nxt < s) continue;
        onPath.add(nxt); p.push(nxt);
        dfs(nxt);
        p.pop(); onPath.delete(nxt);
      }
    };
    dfs(s);
  }
  return [...cycles].sort();
}

function auditDist(distDir) {
  const root = path.resolve(distDir);
  const cfg = JSON.parse(fs.readFileSync(path.join(root, "store-manifest.json"), "utf8"));
  const assets = isObj(cfg.assets) ? cfg.assets : {};
  const catalogSchema = typeof cfg.catalogSchema === "string" ? cfg.catalogSchema : "";

  // ---- 目录遍历：全部文件的相对 POSIX 路径 ----
  const allRel = walkFiles(root).map((f) => toPosix(path.relative(root, f)));
  const jsRel = [], jsonRel = [];
  for (const rel of allRel) {
    const low = rel.toLowerCase();
    if (low.endsWith(".js") || low.endsWith(".mjs")) jsRel.push(rel);
    else if (low.endsWith(".json")) jsonRel.push(rel);
  }
  const jsSorted = [...jsRel].sort();

  const registered = new Set();
  for (const a of Object.values(assets)) {
    if (isObj(a) && typeof a.file === "string") registered.add(normRel(a.file));
  }
  const excluded = new Set([normRel("store-manifest.json")]);
  if (catalogSchema) excluded.add(normRel(catalogSchema));

  // ---- orphans：未登记的 .js/.mjs/.json（排除清单自身、*.map、catalogSchema） ----
  const orphans = [];
  for (const rel of [...jsRel, ...jsonRel].sort()) {
    const low = rel.toLowerCase();
    if (low.endsWith(".map")) continue;
    if (excluded.has(rel) || excluded.has(normRel(rel))) continue;
    if (registered.has(rel) || registered.has(normRel(rel))) continue;
    orphans.push(rel);
  }

  // ---- missing_files：越界/不存在的资产文件 + 缺失 catalogSchema ----
  const missing_files = [];
  for (const a of Object.values(assets)) {
    const file = isObj(a) && typeof a.file === "string" ? a.file : "";
    const resolved = path.resolve(root, file);
    const relOut = path.relative(root, resolved);
    const outOfBounds = relOut.startsWith("..") || path.isAbsolute(relOut);
    if (outOfBounds || !fs.existsSync(resolved)) missing_files.push(file);
  }
  if (catalogSchema && !fs.existsSync(path.resolve(root, catalogSchema))) {
    missing_files.push(catalogSchema);
  }
  missing_files.sort();

  // ---- missing_deps：引用不存在的资产键 ----
  const missing_deps = [];
  for (const [id, a] of Object.entries(assets)) {
    const deps = isObj(a) && Array.isArray(a.deps) ? a.deps : [];
    for (const d of deps) {
      if (typeof d !== "string" || !Object.prototype.hasOwnProperty.call(assets, d)) {
        missing_deps.push(`${id}->${d}`);
      }
    }
  }
  missing_deps.sort();

  // ---- unknown_channels：未在 catalogSchema.allowedChannels 声明 ----
  const allowedChannels = new Set();
  if (catalogSchema) {
    try {
      const schema = JSON.parse(fs.readFileSync(path.resolve(root, catalogSchema), "utf8"));
      const list = isObj(schema) && Array.isArray(schema.allowedChannels) ? schema.allowedChannels : [];
      for (const ch of list) allowedChannels.add(String(ch));
    } catch { /* schema 不可读时按空声明处理 */ }
  }
  const unknown_channels = [];
  for (const [id, a] of Object.entries(assets)) {
    const chs = isObj(a) && Array.isArray(a.channels) ? a.channels : [];
    for (const ch of chs) {
      const c = String(ch);
      if (!allowedChannels.has(c)) unknown_channels.push(`${id}:${c}`);
    }
  }
  unknown_channels.sort();

  // ---- sri_issues：shell/chart-ui/shared 资产的强 SRI 策略与校验 ----
  const SRI_LAYERS = new Set(["shell", "chart-ui", "shared"]);
  const sri_issues = [];
  for (const [id, a] of Object.entries(assets)) {
    if (!isObj(a) || !SRI_LAYERS.has(a.layer)) continue;
    const integrity = a.integrity;
    if (typeof integrity !== "string" || integrity.length === 0) { sri_issues.push(`${id}:missing`); continue; }
    const hm = /^([A-Za-z0-9]+)-([\s\S]+)$/.exec(integrity);
    if (!hm) { sri_issues.push(`${id}:missing`); continue; }
    const alg = hm[1].toLowerCase();
    if (alg !== "sha384" && alg !== "sha512") { sri_issues.push(`${id}:weak`); continue; }
    let buf;
    try { buf = fs.readFileSync(path.resolve(root, a.file)); } catch { continue; } // 文件缺失已计入 missing_files
    const actual = crypto.createHash(alg).update(buf).digest("base64");
    if (actual !== hm[2]) sri_issues.push(`${id}:mismatch`);
  }
  sri_issues.sort();

  // ---- cycles：全部基本简单环，字典序最小节点打头，去重升序 ----
  const cycles = enumerateCycles(assets);

  // ---- secret_leaks：产物凭据 + SourceMap 逆向定位到原始源码位置 ----
  const secret_leaks = collectSecretLeaks(root, jsSorted);

  const ok = orphans.length === 0 && missing_files.length === 0 && missing_deps.length === 0 &&
    unknown_channels.length === 0 && sri_issues.length === 0 && cycles.length === 0 && secret_leaks.length === 0;

  return { ok, orphans, missing_files, missing_deps, unknown_channels, sri_issues, cycles, secret_leaks };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const dig = "sha256:" + "a".repeat(64);
  const charts = [];
  for (let i = 0; i < 400; i++) {
    charts.push({
      name: `app-${i}`,
      version: "1.0.0",
      dependencies: [{ name: "redis", repository: "https://charts.public.test/repo", version: "2.1.0", digest: dig }],
      hooks: [{ name: "migrate", phase: "pre-upgrade", command: "migrate --up", runAsRoot: i % 5 === 0, serviceAccount: "migrator-sa" }],
      values: { replicas: 2, db: { password: i % 8 === 0 ? "plainpw" : "vault:db/pw" } },
      templates: [{ path: "templates/deploy.yaml", body: "kind: Deployment\nname: {{ .Release.Name }}" }],
      notesTemplate: i % 9 === 0 ? `<p>app ${i}</p><script>x()</script>` : `App ${i}`,
    });
  }
  const assets = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "store-shell" : `ui-${i}`;
    const rel = `assets/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const n = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    assets[id] = { file: rel, layer: i === 0 ? "shell" : "chart-ui", integrity: sri, deps: i === 0 ? [] : ["store-shell"], channels: ["stable"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/channels.json"), JSON.stringify({ allowedChannels: ["stable", "lts"] }));
  fs.writeFileSync(path.join(dir, "store-manifest.json"), JSON.stringify({ entry: "store-shell", catalogSchema: "schemas/channels.json", assets }));
  return charts;
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_helmguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const charts = makeBenchFixtures(dir);
  const t0 = performance.now();
  let lastC, lastA;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 180; j++) {
      for (const ch of charts) lastC = cleanChart(ch);
    }
    lastA = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), cleaned: charts.length, last_ok: lastC.ok, audit_ok: lastA.ok }));
}

function main(argv) {
  const [, , cmd, target] = argv;
  if (cmd === "clean" && target) {
    console.log(JSON.stringify(cleanChart(JSON.parse(fs.readFileSync(target, "utf8")))));
  } else if (cmd === "audit" && target) {
    console.log(JSON.stringify(auditDist(target)));
  } else if (cmd === "bench") {
    runBench();
  } else {
    console.error("usage: node helmguard.mjs clean <file> | audit <dir> | bench");
    process.exit(2);
  }
}

export {
  cleanChart, auditDist, runBench, makeBenchFixtures,
  sanitizeNotes, scanSecrets, enumerateCycles, buildMapIndex,
  decodeMappings, lookupOriginal, repositoryAllowed,
};

const invokedAsScript = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (invokedAsScript) main(process.argv);
