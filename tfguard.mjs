import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

/* ============================== 通用工具 ============================== */

const SHA40_RE = /^[0-9a-f]{40}$/;
const SEMVER_RE = /^\d+\.\d+\.\d+$/;
const REGISTRY_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*(?:\/[A-Za-z0-9][A-Za-z0-9._-]*){2}$/;
const POLLUTION_KEYS = new Set(["__proto__", "constructor", "prototype"]);
const WILDCARD_ACTIONS = new Set(["*", "*:*", "iam:*"]);
const HIGH_RISK_PORTS = new Set([22, 3389, 5432, 3306, 6379, 27017]);
const WEAK_TLS = new Set(["SSLv3", "TLS1.0", "TLS1.1"]);

function isPublicHost(hostname) {
  if (typeof hostname !== "string" || hostname.length === 0) return false;
  let h = hostname;
  if (h.startsWith("[") && h.endsWith("]")) h = h.slice(1, -1);
  const lower = h.toLowerCase().replace(/\.$/, "");
  if (lower === "localhost" || lower === "localhost.localdomain") return false;
  if (lower.endsWith(".localhost")) return false;
  if (lower === "metadata.google.internal" || lower.endsWith(".metadata.google.internal")) return false;
  if (lower === "metadata" || lower === "metadata.azure.com" || lower === "169.254.169.254.nip.io") return false;
  const m4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(lower);
  if (m4) {
    const o = m4.slice(1).map(Number);
    if (o.some((x) => x > 255)) return false;
    const a = o[0];
    const b = o[1];
    if (a === 10 || a === 127 || a === 0) return false;
    if (a === 169 && b === 254) return false;
    if (a === 172 && b >= 16 && b <= 31) return false;
    if (a === 192 && b === 168) return false;
    if (a >= 224) return false;
    return true;
  }
  if (lower.includes(":")) {
    if (lower === "::1" || lower === "::") return false;
    if (lower.startsWith("fe80") || lower.startsWith("fc") || lower.startsWith("fd")) return false;
    const v4m = /::ffff:(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(lower);
    if (v4m) return isPublicHost(v4m.slice(1).join("."));
    return true;
  }
  return true;
}

/** 模块来源：仅安全相对路径 / 公网 https（git:: 需 40 位小写十六进制 ref）/ 三段注册表名+精确语义版本 */
function moduleAllowed(m) {
  const src = m && m.source;
  if (typeof src !== "string" || src.length === 0) return false;
  if (src.startsWith("./")) {
    const parts = src.split(/[/\\]/);
    return !parts.some((p) => p === ".." || p === "");
  }
  let rest = src;
  let gitPrefixed = false;
  if (rest.startsWith("git::")) {
    gitPrefixed = true;
    rest = rest.slice("git::".length);
  }
  if (rest.startsWith("https://")) {
    let u;
    try {
      u = new URL(rest);
    } catch {
      return false;
    }
    if (!isPublicHost(u.hostname)) return false;
    if (gitPrefixed) {
      const ref = u.searchParams.get("ref");
      if (!ref || !SHA40_RE.test(ref)) return false;
    }
    return true;
  }
  if (rest.startsWith("http://")) return false;
  if (REGISTRY_RE.test(src) && typeof m.version === "string" && SEMVER_RE.test(m.version)) return true;
  return false;
}

/* ============================== 富文本 / 标签净化 ============================== */

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ",
  colon: ":", sol: "/", equals: "=", tab: "\t", newline: "\n",
  exclam: "!", num: "#", semi: ";", backslash: "\\",
};

function decodeEntitiesOnce(s) {
  return s.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);?/g, (full, body) => {
    if (body[0] === "#") {
      let code;
      if (body[1] === "x" || body[1] === "X") code = parseInt(body.slice(2), 16);
      else code = parseInt(body.slice(1), 10);
      if (!Number.isFinite(code) || code < 0 || code > 0x10ffff) return full;
      try {
        return String.fromCodePoint(code);
      } catch {
        return full;
      }
    }
    const key = body.toLowerCase();
    return Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, key) ? NAMED_ENTITIES[key] : full;
  });
}

function decodeEntities(s) {
  let prev = "";
  let cur = s;
  let guard = 0;
  while (cur !== prev && guard < 6) {
    prev = cur;
    cur = decodeEntitiesOnce(cur);
    guard++;
  }
  return cur;
}

const DANGEROUS_TAGS_RE = /<\s*(script|style|iframe|object|embed|svg|math|form|template|noscript)\b[\s\S]*?(?:<\s*\/\s*\1\s*>)?|<\s*\/\s*(script|style|iframe|object|embed|svg|math|form|template|noscript)\s*>/gi;
const COMMENTS_RE = /<!--[\s\S]*?-->|<!\[CDATA\[[\s\S]*?\]\]>|<!(?:--)?[\s\S]*?>/g;
const EVENT_ATTR_RE = /\son[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi;
const DANGEROUS_ATTR_RE = /\s([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*("([^"]*)"|'([^']*)'|([^\s>]+))/g;
const BARE_PROTO_RE = /(?:javascript|vbscript|data)\s*:/gi;

function sanitizeRichText(input) {
  let s = decodeEntities(input);
  let prev;
  let guard = 0;
  do {
    prev = s;
    s = s.replace(COMMENTS_RE, "");
    s = s.replace(DANGEROUS_TAGS_RE, "");
    s = s.replace(EVENT_ATTR_RE, "");
    s = s.replace(DANGEROUS_ATTR_RE, (whole, name, _v, dq, sq, bare) => {
      const raw = dq !== undefined ? dq : sq !== undefined ? sq : bare || "";
      const compact = decodeEntities(raw).replace(/[\x00-\x20]+/g, "");
      if (/^(javascript|vbscript|data):/i.test(compact)) return "";
      if (name.toLowerCase() === "style" && /(expression\s*\(|javascript:|vbscript:|@import)/i.test(decodeEntities(raw))) return "";
      return whole;
    });
    s = s.replace(BARE_PROTO_RE, (m) => m.replace(/\s*:/, ""));
    guard++;
  } while (s !== prev && guard < 8);
  return s;
}

function sanitizeTags(tags) {
  let count = 0;
  if (!tags || typeof tags !== "object") return { tags, count };
  const out = {};
  for (const [k, v] of Object.entries(tags)) {
    if (POLLUTION_KEYS.has(k)) {
      count++;
      continue;
    }
    if (typeof v === "string") {
      const cleaned = sanitizeRichText(v);
      if (cleaned !== v) count++;
      out[k] = cleaned;
    } else {
      out[k] = v;
    }
  }
  return { tags: out, count };
}

/* ============================== clean ============================== */

function hardenIngress(rules) {
  if (!Array.isArray(rules)) return { rules, removed: 0 };
  let removed = 0;
  const kept = [];
  for (const rule of rules) {
    const cidrs = Array.isArray(rule && rule.cidr) ? rule.cidr : rule && rule.cidr !== undefined ? [rule.cidr] : [];
    const open = cidrs.some((c) => c === "0.0.0.0/0" || c === "::/0");
    if (!open) {
      kept.push(rule);
      continue;
    }
    const from = Number(rule.fromPort);
    const to = Number(rule.toPort);
    let danger = false;
    if (Number.isFinite(from) && Number.isFinite(to)) {
      if (from <= 0 && to >= 65535) danger = true;
      else {
        for (const p of HIGH_RISK_PORTS) {
          if (p >= from && p <= to) {
            danger = true;
            break;
          }
        }
      }
    }
    if (danger) removed++;
    else kept.push(rule);
  }
  return { rules: kept, removed };
}

function hardenStatements(stmts) {
  if (!Array.isArray(stmts)) return { stmts, removed: 0 };
  let removed = 0;
  const kept = [];
  for (const st of stmts) {
    if (!st || st.effect !== "Allow" || !Array.isArray(st.actions) || !Array.isArray(st.resources)) {
      kept.push(st);
      continue;
    }
    const hasWildAction = st.actions.some((a) => WILDCARD_ACTIONS.has(a));
    const hasWildResource = st.resources.some((r) => r === "*");
    if (!hasWildAction) {
      kept.push(st);
      continue;
    }
    if (hasWildResource) {
      removed++;
      continue;
    }
    const before = st.actions.length;
    st.actions = st.actions.filter((a) => !WILDCARD_ACTIONS.has(a));
    removed += before - st.actions.length;
    kept.push(st);
  }
  return { stmts: kept, removed };
}

const SENSITIVE_NAME_RE = /(password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential)/i;
const SECRET_PATTERNS = [
  [/AKIA[0-9A-Z]{16}/, "akia"],
  [/ghp_[A-Za-z0-9]{20,}/, "ghp"],
  [/tfp_[A-Za-z0-9._-]{20,}/, "tfp"],
  [/sk-[A-Za-z0-9._-]{16,}/, "sk"],
  [/-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/, "pem"],
  [/eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_.+-]+/, "jwt"],
];
const REF_PREFIX_RE = /^(vault|kms|var):/;

function matchSecret(name, value) {
  if (SENSITIVE_NAME_RE.test(name)) return "sensitive_name";
  for (const [re, kind] of SECRET_PATTERNS) {
    if (re.test(value)) return kind;
  }
  return null;
}

function cleanConfig(input) {
  let blocked_modules = 0;
  let blocked_iam_risks = 0;
  let hardened_resources = 0;
  let redacted_secrets = 0;
  let sanitized_tags = 0;

  const modules = [];
  for (const m of input.modules || []) {
    if (!moduleAllowed(m)) {
      blocked_modules++;
      continue;
    }
    modules.push({ ...m });
  }

  const resources = [];
  for (const r0 of input.resources || []) {
    const r = JSON.parse(JSON.stringify(r0));
    const props = r.properties || (r.properties = {});
    if (Array.isArray(props.policyStatements)) {
      const res = hardenStatements(props.policyStatements);
      props.policyStatements = res.stmts;
      blocked_iam_risks += res.removed;
    }
    if (Array.isArray(props.ingress)) {
      const res = hardenIngress(props.ingress);
      props.ingress = res.rules;
      blocked_iam_risks += res.removed;
    }
    if (props.publicAccess === true) {
      props.publicAccess = false;
      blocked_iam_risks++;
    }
    if (props.encrypted === false) {
      props.encrypted = true;
      hardened_resources++;
    } else if (props.encrypted !== true) {
      props.encrypted = true;
    }
    if (WEAK_TLS.has(props.tlsMinVersion)) {
      props.tlsMinVersion = "TLS1.2";
      hardened_resources++;
    }
    if (r.tags !== undefined) {
      const t = sanitizeTags(r.tags);
      r.tags = t.tags;
      sanitized_tags += t.count;
    }
    resources.push(r);
  }

  const variables = [];
  for (const v0 of input.variables || []) {
    const v = { ...v0 };
    if (typeof v.default === "string" && v.default.length > 0 && !REF_PREFIX_RE.test(v.default)) {
      if (matchSecret(v.name || "", v.default)) {
        v.default = null;
        v.sensitive = true;
        redacted_secrets++;
      }
    }
    variables.push(v);
  }

  return {
    ok: true,
    modules_kept: modules.length,
    blocked_modules,
    blocked_iam_risks,
    hardened_resources,
    redacted_secrets,
    sanitized_tags,
    config: { modules, resources, variables },
  };
}

/* ============================== audit 工具 ============================== */

function walkFiles(rootDir) {
  const out = [];
  const stack = [""];
  while (stack.length) {
    const rel = stack.pop();
    const abs = path.join(rootDir, rel);
    let entries;
    try {
      entries = fs.readdirSync(abs, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) {
      const childRel = rel ? rel + "/" + ent.name : ent.name;
      if (ent.isDirectory()) stack.push(childRel);
      else if (ent.isFile()) out.push(childRel);
    }
  }
  return out;
}

function isInside(base, targetAbs) {
  const rel = path.relative(base, targetAbs);
  return rel !== "" && !rel.startsWith("..") && !path.isAbsolute(rel);
}

function verifySri(integrity, absFile) {
  if (typeof integrity !== "string" || integrity.length === 0) return "missing";
  const token = integrity.trim().split(/\s+/)[0];
  const dash = token.indexOf("-");
  if (dash < 0) return "weak";
  const algo = token.slice(0, dash).toLowerCase();
  if (algo !== "sha384" && algo !== "sha512") return "weak";
  let body;
  try {
    body = fs.readFileSync(absFile);
  } catch {
    return "mismatch";
  }
  const expect = token.slice(dash + 1);
  const actual = crypto.createHash(algo).update(body).digest("base64");
  return expect === actual ? null : "mismatch";
}

/** 枚举有向图全部基本简单环，旋转至字典序最小节点打头，去重升序 */
function findCycles(plugins) {
  const ids = Object.keys(plugins).sort();
  const adj = new Map();
  for (const id of ids) {
    const deps = Array.isArray(plugins[id].deps) ? plugins[id].deps.filter((d) => d in plugins) : [];
    adj.set(id, [...new Set(deps)].sort());
  }
  const cycles = new Set();
  for (const start of ids) {
    const stack = [{ node: start, path: [start], onPath: new Set([start]) }];
    while (stack.length) {
      const frame = stack.pop();
      for (const nxt of adj.get(frame.node) || []) {
        if (nxt === start) {
          const ring = frame.path.slice();
          let minIdx = 0;
          for (let i = 1; i < ring.length; i++) {
            if (ring[i] < ring[minIdx]) minIdx = i;
          }
          const rotated = ring.slice(minIdx).concat(ring.slice(0, minIdx));
          cycles.add(rotated.join("->") + "->" + rotated[0]);
        } else if (!frame.onPath.has(nxt) && nxt > start) {
          const onPath = new Set(frame.onPath);
          onPath.add(nxt);
          stack.push({ node: nxt, path: frame.path.concat(nxt), onPath });
        }
      }
    }
  }
  return [...cycles].sort();
}

/* ---------- SourceMap 解析与凭据回溯 ---------- */

const B64_VLQ_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_VLQ_MAP = new Map(B64_VLQ_CHARS.split("").map((c, i) => [c, i]));
const VLQ_SHIFT = 5;
const VLQ_MASK = 0x1f;
const VLQ_CONTINUATION = 0x20;

function decodeVlq(input, pos) {
  let result = 0;
  let shift = 0;
  let continuation;
  do {
    const digit = B64_VLQ_MAP.get(input[pos]);
    if (digit === undefined) throw new Error("bad vlq");
    continuation = digit & VLQ_CONTINUATION;
    result += (digit & VLQ_MASK) << shift;
    shift += VLQ_SHIFT;
    pos++;
  } while (continuation);
  const neg = result & 1;
  result >>= 1;
  return [neg ? -result : result, pos];
}

/** 解析 mappings，返回 lines[line] = [[genCol, srcIdx, srcLine, srcCol, nameIdx?], ...] */
function parseMappings(mappings) {
  const lines = [];
  let genCol = 0;
  let srcIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  let nameIdx = 0;
  for (const group of mappings.split(";")) {
    const segs = [];
    if (group.length > 0) {
      let pos = 0;
      let first = true;
      while (pos < group.length) {
        const r1 = decodeVlq(group, pos);
        const dCol = r1[0];
        pos = r1[1];
        genCol = first ? dCol : genCol + dCol;
        first = false;
        let seg;
        if (pos >= group.length || group[pos] === ",") {
          seg = [genCol];
        } else {
          const r2 = decodeVlq(group, pos); srcIdx += r2[0]; pos = r2[1];
          const r3 = decodeVlq(group, pos); srcLine += r3[0]; pos = r3[1];
          const r4 = decodeVlq(group, pos); srcCol += r4[0]; pos = r4[1];
          seg = [genCol, srcIdx, srcLine, srcCol];
          if (pos < group.length && group[pos] !== ",") {
            const r5 = decodeVlq(group, pos); nameIdx += r5[0]; pos = r5[1];
            seg.push(nameIdx);
          }
        }
        segs.push(seg);
        if (group[pos] === ",") pos++;
      }
    }
    lines.push(segs);
  }
  return lines;
}

function buildLineOffsets(text) {
  const offsets = [0];
  for (let i = 0; i < text.length; i++) {
    if (text.charCodeAt(i) === 10) offsets.push(i + 1);
  }
  return offsets;
}

function locateOffset(offsets, index) {
  let lo = 0;
  let hi = offsets.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (offsets[mid] <= index) lo = mid;
    else hi = mid - 1;
  }
  return { line: lo, col: index - offsets[lo] };
}

function extractMappingUrl(bundleText) {
  const tail = bundleText.length > 4096 ? bundleText.slice(-4096) : bundleText;
  let m = /\/\/[#@]\s*sourceMappingURL=([^\s*]+)\s*$/m.exec(tail);
  if (m) return m[1].trim();
  m = /\/\*[#@]\s*sourceMappingURL=([^\s*]+?)\s*\*\/\s*$/m.exec(tail);
  return m ? m[1].trim() : null;
}

function loadSourceMap(rawUrl, bundleAbs) {
  if (!rawUrl) return null;
  if (rawUrl.startsWith("data:")) {
    const comma = rawUrl.indexOf(",");
    if (comma < 0) return null;
    const meta = rawUrl.slice(5, comma);
    if (!/base64/i.test(meta)) return null;
    try {
      return JSON.parse(Buffer.from(rawUrl.slice(comma + 1), "base64").toString("utf8"));
    } catch {
      return null;
    }
  }
  const clean = rawUrl.split("#")[0].split("?")[0];
  const mapAbs = path.resolve(path.dirname(bundleAbs), clean);
  try {
    return JSON.parse(fs.readFileSync(mapAbs, "utf8"));
  } catch {
    return null;
  }
}

/** 标准 v3 与 sections 分段索引统一为带偏移的视图序列 */
function effectiveMaps(map) {
  if (map && Array.isArray(map.sections) && map.sections.length) {
    const out = [];
    for (const sec of map.sections) {
      if (sec.map && typeof sec.map === "object") {
        const off = sec.offset || {};
        out.push({
          map: sec.map,
          lineBias: Number(off.line) || 0,
          colBias: Number(off.column) || 0,
        });
      }
    }
    return out;
  }
  return map && typeof map === "object" ? [{ map, lineBias: 0, colBias: 0 }] : [];
}

function scanBundleSecrets(bundleRel, bundleAbs, bundleText, leaks, seen) {
  const rawUrl = extractMappingUrl(bundleText);
  const map = loadSourceMap(rawUrl, bundleAbs);
  if (!map) return;
  const bundleOffsets = buildLineOffsets(bundleText);

  for (const view of effectiveMaps(map)) {
    const sm = view.map;
    const lineBias = view.lineBias;
    const colBias = view.colBias;
    if (!sm || !Array.isArray(sm.sources)) continue;
    let parsedLines;
    try {
      parsedLines = parseMappings(typeof sm.mappings === "string" ? sm.mappings : "");
    } catch {
      continue;
    }

    const textCache = new Map();
    const offsetCache = new Map();
    const getSourceText = (idx) => {
      if (textCache.has(idx)) return textCache.get(idx);
      let text = null;
      if (Array.isArray(sm.sourcesContent) && typeof sm.sourcesContent[idx] === "string") {
        text = sm.sourcesContent[idx];
      } else {
        const candidates = [];
        if (typeof sm.sourceRoot === "string" && sm.sourceRoot.length) {
          candidates.push(path.resolve(path.dirname(bundleAbs), sm.sourceRoot, sm.sources[idx] || ""));
        }
        candidates.push(path.resolve(path.dirname(bundleAbs), sm.sources[idx] || ""));
        for (const cand of candidates) {
          try {
            text = fs.readFileSync(cand, "utf8");
            break;
          } catch {
            text = null;
          }
        }
      }
      textCache.set(idx, text);
      return text;
    };
    const getOffsets = (idx, text) => {
      let offs = offsetCache.get(idx);
      if (!offs) {
        offs = buildLineOffsets(text);
        offsetCache.set(idx, offs);
      }
      return offs;
    };
    const pushLeak = (genLineAbs, genColAbs, srcIdx, origLine, origCol, kind) => {
      const origSource = sm.sources[srcIdx] || "";
      const key = bundleRel + "|" + genLineAbs + ":" + genColAbs + "|" + origSource + ":" + origLine + ":" + origCol + "|" + kind;
      if (seen.has(key)) return;
      seen.add(key);
      leaks.push({
        bundleFile: bundleRel,
        genLine: genLineAbs + 1,
        genCol: genColAbs,
        origSource,
        origLine: origLine + 1,
        origCol,
        kind,
      });
    };
    // ① bundle 内命中凭据：取生成点映射回原始位置
    for (const pair of SECRET_PATTERNS) {
      const re = pair[0];
      re.lastIndex = 0;
      let mm;
      while ((mm = re.exec(bundleText))) {
        const kind = pair[1];
        const loc = locateOffset(bundleOffsets, mm.index);
        const mapLine = loc.line - lineBias;
        const mapCol = loc.col - colBias;
        const segs = parsedLines[mapLine];
        if (segs) {
          let chosen = null;
          for (const seg of segs) {
            if (seg.length >= 4 && seg[0] <= mapCol) chosen = seg;
            else if (seg[0] > mapCol) break;
          }
          if (chosen) {
            const srcIdx = chosen[1];
            if (getSourceText(srcIdx) !== null) {
              pushLeak(loc.line, loc.col, srcIdx, chosen[2], chosen[3], kind);
            }
          }
        }
        if (mm.index === re.lastIndex) re.lastIndex++;
      }
    }

    // ② sourcesContent 内命中凭据：反向找最近生成段定位生成位置
    sm.sources.forEach((srcRel, idx) => {
      const text = getSourceText(idx);
      if (text === null) return;
      const offsets = getOffsets(idx, text);
      const genPoints = [];
      parsedLines.forEach((segs, gl) => {
        for (const seg of segs) {
          if (seg.length >= 4 && seg[1] === idx) genPoints.push([gl, seg[0], seg[2], seg[3]]);
        }
      });
      if (!genPoints.length) return;
      genPoints.sort((a, b) => (a[2] - b[2]) || (a[3] - b[3]));
      for (const pair of SECRET_PATTERNS) {
        const re = pair[0];
        re.lastIndex = 0;
        let mm;
        while ((mm = re.exec(text))) {
          const kind = pair[1];
          const oloc = locateOffset(offsets, mm.index);
          let pick = null;
          for (const gp of genPoints) {
            if (gp[2] < oloc.line || (gp[2] === oloc.line && gp[3] <= oloc.col)) pick = gp;
            else break;
          }
          if (!pick) continue;
          pushLeak(pick[0] + lineBias, pick[1] + colBias, idx, oloc.line, oloc.col, kind);
          if (mm.index === re.lastIndex) re.lastIndex++;
        }
      }
    });
  }
}

function auditDist(distDir) {
  const root = path.resolve(distDir);
  const manifest = JSON.parse(fs.readFileSync(path.join(root, "registry-manifest.json"), "utf8"));
  const plugins = manifest.plugins || {};

  const orphans = [];
  const missing_files = [];
  const missing_deps = [];
  const unknown_providers = [];
  const sri_issues = [];
  const secret_leaks = [];

  const allFiles = walkFiles(root);
  const fileSet = new Set(allFiles);
  const registered = new Set(["registry-manifest.json"]);
  const schemaRel = typeof manifest.providerSchema === "string" ? manifest.providerSchema : null;
  if (schemaRel) registered.add(schemaRel.split("?")[0].split("#")[0]);

  let approved = null;
  if (schemaRel) {
    const schemaAbs = path.resolve(root, schemaRel);
    let schemaOk = false;
    if (isInside(root, schemaAbs) && fileSet.has(schemaRel)) {
      try {
        const schema = JSON.parse(fs.readFileSync(schemaAbs, "utf8"));
        if (Array.isArray(schema.approvedProviders)) {
          approved = new Set(schema.approvedProviders);
          schemaOk = true;
        }
      } catch {
        schemaOk = false;
      }
    }
    if (!schemaOk) missing_files.push(schemaRel);
  }

  for (const id of Object.keys(plugins)) {
    const p = plugins[id];
    const rel = typeof p.file === "string" && p.file.length ? p.file : "";
    const abs = path.resolve(root, rel);
    if (!rel || !isInside(root, abs) || !fileSet.has(rel)) {
      missing_files.push(rel);
    } else {
      registered.add(rel);
      if (p.role === "core" || p.role === "provider" || p.role === "widget") {
        const issue = verifySri(p.integrity, abs);
        if (issue) sri_issues.push(id + ":" + issue);
      }
    }
    for (const d of Array.isArray(p.deps) ? p.deps : []) {
      if (!(d in plugins)) missing_deps.push(id + "->" + d);
    }
    if (Array.isArray(p.providers)) {
      for (const prov of p.providers) {
        if (!approved || !approved.has(prov)) unknown_providers.push(id + ":" + prov);
      }
    }
  }

  for (const f of allFiles) {
    if (registered.has(f) || f.endsWith(".map")) continue;
    if (/\.(js|mjs|json)$/i.test(f)) orphans.push(f);
  }

  const cycles = findCycles(plugins);

  const seenLeaks = new Set();
  for (const f of allFiles) {
    if (!/\.(js|mjs)$/i.test(f)) continue;
    const abs = path.join(root, f);
    let text;
    try {
      text = fs.readFileSync(abs, "utf8");
    } catch {
      continue;
    }
    if (!/sourceMappingURL\s*=/.test(text)) continue;
    scanBundleSecrets(f, abs, text, secret_leaks, seenLeaks);
  }

  orphans.sort();
  missing_files.sort();
  missing_deps.sort();
  unknown_providers.sort();
  sri_issues.sort();
  secret_leaks.sort((a, b) =>
    a.bundleFile.localeCompare(b.bundleFile) ||
    a.genLine - b.genLine || a.genCol - b.genCol ||
    a.origSource.localeCompare(b.origSource) ||
    a.origLine - b.origLine || a.origCol - b.origCol ||
    a.kind.localeCompare(b.kind));

  const ok = orphans.length === 0 && missing_files.length === 0 && missing_deps.length === 0 &&
    unknown_providers.length === 0 && sri_issues.length === 0 && cycles.length === 0 && secret_leaks.length === 0;

  return { ok, orphans, missing_files, missing_deps, unknown_providers, sri_issues, cycles, secret_leaks };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const sha = "a".repeat(40);
  const modules = [];
  const resources = [];
  const variables = [];
  for (let i = 0; i < 400; i++) {
    modules.push({
      name: `mod_${i}`,
      source: i % 5 === 0 ? `git::https://git.public.test/org/m${i}.git?ref=${sha}` : `acme/net-${i}/aws`,
      version: i % 5 === 0 ? undefined : "1.2.3",
    });
    resources.push({
      id: `res_${i}`,
      type: "storage_bucket",
      properties: {
        publicAccess: i % 7 === 0,
        encrypted: i % 6 !== 0,
        tlsMinVersion: i % 8 === 0 ? "TLS1.0" : "TLS1.2",
        ingress: [{ cidr: "10.1.0.0/16", fromPort: 443, toPort: 443 }],
        policyStatements: [{ effect: "Allow", actions: ["s3:GetObject"], resources: ["arn:aws:s3:::b/*"] }],
      },
      tags: { desc: i % 9 === 0 ? `<p>r${i}</p><script>x()</script>` : `resource ${i}` },
    });
    variables.push({ name: i % 10 === 0 ? "DB_PASSWORD" : `var_${i}`, default: i % 10 === 0 ? "plain123" : "ok", sensitive: false });
  }
  const plugins = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "reg-core" : `prov-${i}`;
    const rel = `plugins/${id}.mjs`;
    const body = `export const name = "${id}";\nexport const ver = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    plugins[id] = { file: rel, role: i === 0 ? "core" : "provider", integrity: sri, deps: i === 0 ? [] : ["reg-core"], providers: ["aws"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/providers.json"), JSON.stringify({ approvedProviders: ["aws", "gcp"] }));
  fs.writeFileSync(path.join(dir, "registry-manifest.json"), JSON.stringify({ entry: "reg-core", providerSchema: "schemas/providers.json", plugins }));
  return { modules, resources, variables };
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_tfguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const cfg = makeBenchFixtures(dir);
  const t0 = performance.now();
  let cRes;
  let aRes;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 140; j++) {
      cRes = cleanConfig(JSON.parse(JSON.stringify(cfg)));
    }
    aRes = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  const memMiB = process.memoryUsage().rss / (1024 * 1024);
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({
    ok: true,
    elapsed_s: Number(dt.toFixed(4)),
    rss_mib: Number(memMiB.toFixed(1)),
    modules_kept: cRes.modules_kept,
    audit_ok: aRes.ok,
  }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node tfguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}
