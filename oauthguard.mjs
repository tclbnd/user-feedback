import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";
import { fileURLToPath } from "node:url";

/* ============================ clean: OIDC 配置净化 ============================ */

const STRONG_ALGS = new Set([
  "RS256", "RS384", "RS512",
  "ES256", "ES384", "ES512",
  "PS256", "PS384", "PS512",
  "EdDSA",
]);
const BLOCKED_GRANTS = new Set([
  "implicit",
  "password",
  "urn:ietf:params:oauth:grant-type:password",
]);
const PROVIDER_ENDPOINTS = [
  "issuer",
  "jwks_uri",
  "authorization_endpoint",
  "token_endpoint",
  "userinfo_endpoint",
];

function isBlockedHost(hostname) {
  if (!hostname) return true;
  const h = hostname.toLowerCase().replace(/\.$/, "");
  if (h === "localhost") return true;
  if (h.endsWith(".local") || h.endsWith(".internal")) return true;
  // 裸 IPv6（new URL 的 hostname 仍带方括号，统一剥离）
  if (h.includes(":")) {
    const ip = h.replace(/^\[/, "").replace(/\]$/, "").toLowerCase();
    if (ip === "::1" || ip === "::") return true;
    if (ip.startsWith("fe80")) return true;
    if (ip.startsWith("fc") || ip.startsWith("fd")) return true;
    return false;
  }
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(h);
  if (m) {
    const [a, b] = [Number(m[1]), Number(m[2])];
    if (Number(m[3]) > 255 || Number(m[4]) > 255) return true;
    if (a === 0) return true;            // 0.0.0.0/8 本机通配
    if (a === 127) return true;          // 回环
    if (a === 10) return true;           // 私网
    if (a === 169 && b === 254) return true; // 链路本地/云元数据
    if (a === 192 && b === 168) return true; // 私网
    if (a === 172 && b >= 16 && b <= 31) return true; // 私网
    return false;
  }
  return false;
}

function isSafePublicHttpsUrl(u) {
  if (typeof u !== "string" || u.length === 0) return false;
  if (!u.startsWith("https://")) return false;
  // 无空白/控制字符、无反斜杠、无 @ 凭据段、无 * 通配符、无 # 片段
  if (/[\x00-\x1f\x7f]/.test(u)) return false;
  if (/[\s\\@*#]/.test(u)) return false;
  // 路径中无 .. 段（须在 URL 归一化之前基于原始字符串判定）
  const rawPath = u.slice(8).split(/[?#]/)[0];
  if (rawPath.split("/").includes("..")) return false;
  let parsed;
  try {
    parsed = new URL(u);
  } catch {
    return false;
  }
  if (parsed.protocol !== "https:") return false;
  if (parsed.username !== "" || parsed.password !== "") return false;
  if (parsed.hash !== "") return false;
  if (isBlockedHost(parsed.hostname)) return false;
  return true;
}

export function cleanConfig(raw) {
  const cfg = structuredClone(raw || {});
  const violations = new Set();
  let blockedSsrf = 0;
  let blockedAlg = 0;
  let blockedRedirect = 0;
  let blockedFlow = 0;

  const provider = cfg.provider && typeof cfg.provider === "object" ? cfg.provider : null;
  if (provider) {
    for (const field of PROVIDER_ENDPOINTS) {
      if (!(field in provider)) continue;
      if (!isSafePublicHttpsUrl(provider[field])) {
        delete provider[field];
        blockedSsrf += 1;
        violations.add(`provider:${field}`);
      }
    }
    if (Array.isArray(provider.id_token_signing_alg_values_supported)) {
      const before = provider.id_token_signing_alg_values_supported.length;
      provider.id_token_signing_alg_values_supported =
        provider.id_token_signing_alg_values_supported.filter((a) => STRONG_ALGS.has(a));
      const removed = before - provider.id_token_signing_alg_values_supported.length;
      if (removed > 0) {
        blockedAlg += removed;
        violations.add("provider:weak_signing_alg");
      }
    }
    if (Array.isArray(provider.code_challenge_methods_supported)) {
      const before = provider.code_challenge_methods_supported.length;
      provider.code_challenge_methods_supported =
        provider.code_challenge_methods_supported.filter((m) => m !== "plain");
      const removed = before - provider.code_challenge_methods_supported.length;
      if (removed > 0) {
        blockedAlg += removed;
        violations.add("provider:plain_pkce");
      }
      if (provider.code_challenge_methods_supported.length === 0) {
        provider.code_challenge_methods_supported = ["S256"];
      }
    }
  }

  if (Array.isArray(cfg.clients)) {
    for (const client of cfg.clients) {
      if (!client || typeof client !== "object") continue;
      const id = String(client.client_id);

      if (Array.isArray(client.redirect_uris)) {
        const before = client.redirect_uris.length;
        client.redirect_uris = client.redirect_uris.filter((r) => isSafePublicHttpsUrl(r));
        const removed = before - client.redirect_uris.length;
        if (removed > 0) {
          blockedRedirect += removed;
          violations.add(`client:${id}:unsafe_redirect`);
        }
      }

      if (Array.isArray(client.grant_types)) {
        const before = client.grant_types.length;
        client.grant_types = client.grant_types.filter(
          (g) => !BLOCKED_GRANTS.has(String(g).toLowerCase()),
        );
        const removed = before - client.grant_types.length;
        if (removed > 0) {
          blockedFlow += removed;
          violations.add(`client:${id}:deprecated_grant`);
        }
      }

      if (Array.isArray(client.response_types)) {
        const before = client.response_types.length;
        client.response_types = client.response_types.filter((rt) => {
          const parts = String(rt).trim().split(/\s+/);
          return !parts.includes("token") && !parts.includes("id_token");
        });
        const removed = before - client.response_types.length;
        if (removed > 0) {
          blockedFlow += removed;
          violations.add(`client:${id}:implicit_response`);
        }
      }

      if (client.require_pkce !== true) {
        client.require_pkce = true;
        blockedFlow += 1;
        violations.add(`client:${id}:pkce_disabled`);
      }
      if ("pkce_method" in client && client.pkce_method !== "S256") {
        client.pkce_method = "S256";
        blockedAlg += 1;
        violations.add(`client:${id}:weak_pkce_method`);
      }

      if (
        typeof client.client_secret === "string" &&
        client.client_secret.length > 0 &&
        !client.client_secret.startsWith("env:") &&
        !client.client_secret.startsWith("vault:")
      ) {
        client.client_secret = "***REDACTED***";
        blockedFlow += 1;
        violations.add(`client:${id}:plaintext_secret`);
      }
    }
  }

  return {
    ok: true,
    config: cfg,
    oidc_violations: [...violations].sort(),
    blocked_ssrf: blockedSsrf,
    blocked_alg: blockedAlg,
    blocked_redirect: blockedRedirect,
    blocked_flow: blockedFlow,
  };
}

/* ============================ audit: 发布目录安全审计 ============================ */

const SCAN_EXTS = new Set([".js", ".mjs", ".json", ".map"]);
const CODE_EXTS = new Set([".js", ".mjs"]);

function collectFiles(rootDir, exts) {
  const out = [];
  const stack = [rootDir];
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
      } else if (ent.isFile() && exts.has(path.extname(ent.name))) {
        out.push(path.relative(rootDir, full).split(path.sep).join("/"));
      }
    }
  }
  return out;
}

function readJsonSafe(fp) {
  try {
    return JSON.parse(fs.readFileSync(fp, "utf8"));
  } catch {
    return null;
  }
}

const SRI_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/=]+)$/;

export function findImportCycles(graph) {
  // Tarjan 强连通分量（迭代版，避免大图爆栈）
  const indexOf = new Map();
  const low = new Map();
  const onStack = new Set();
  const tarjanStack = [];
  let idx = 0;
  const sccs = [];
  for (const start of graph.keys()) {
    if (indexOf.has(start)) continue;
    // 帧：v 为当前节点，edge 为下一条待处理邻接边下标
    const work = [{ v: start, edge: 0 }];
    indexOf.set(start, idx);
    low.set(start, idx);
    idx += 1;
    tarjanStack.push(start);
    onStack.add(start);
    while (work.length) {
      const frame = work[work.length - 1];
      const neigh = [...(graph.get(frame.v) || [])];
      if (frame.edge < neigh.length) {
        const cursor = frame.edge;
        frame.edge = cursor + 1;
        const w = neigh[cursor];
        if (!indexOf.has(w)) {
          indexOf.set(w, idx);
          low.set(w, idx);
          idx += 1;
          tarjanStack.push(w);
          onStack.add(w);
          work.push({ v: w, edge: 0 });
        } else if (onStack.has(w)) {
          low.set(frame.v, Math.min(low.get(frame.v), indexOf.get(w)));
        }
      } else {
        // 子节点全部处理完：先向上传播 low-link，再判定 SCC 根
        work.pop();
        if (work.length) {
          const parent = work[work.length - 1].v;
          low.set(parent, Math.min(low.get(parent), low.get(frame.v)));
        }
        if (low.get(frame.v) === indexOf.get(frame.v)) {
          const comp = [];
          let w;
          do {
            w = tarjanStack.pop();
            onStack.delete(w);
            comp.push(w);
          } while (w !== frame.v);
          if (comp.length > 1) sccs.push(comp);
          else if ((graph.get(comp[0]) || new Set()).has(comp[0])) sccs.push(comp);
        }
      }
    }
  }

  const cycles = new Set();
  for (const comp of sccs) {
    const nodes = comp.sort();
    const inComp = new Set(nodes);
    const sub = new Map();
    for (const n of nodes) {
      sub.set(n, [...(graph.get(n) || [])].filter((d) => inComp.has(d)));
    }
    // Johnson 式简单环枚举
    const blocked = new Set();
    const blockedMap = new Map();
    const pathStack = [];
    const unblock = (u) => {
      const stk = [u];
      while (stk.length) {
        const x = stk.pop();
        if (!blocked.has(x)) continue;
        blocked.delete(x);
        const bs = blockedMap.get(x);
        if (bs) {
          blockedMap.delete(x);
          for (const w of bs) stk.push(w);
        }
      }
    };
    const circuit = (v, s) => {
      let found = false;
      pathStack.push(v);
      blocked.add(v);
      for (const w of sub.get(v) || []) {
        if (w === s) {
          const cyc = [...pathStack];
          let minPos = 0;
          for (let i = 1; i < cyc.length; i++) {
            if (cyc[i] < cyc[minPos]) minPos = i;
          }
          const rotated = cyc.slice(minPos).concat(cyc.slice(0, minPos));
          cycles.add(rotated.concat(rotated[0]).join(" -> "));
          found = true;
        } else if (!blocked.has(w)) {
          if (circuit(w, s)) found = true;
        }
      }
      if (found) unblock(v);
      else {
        for (const w of sub.get(v) || []) {
          const bs = blockedMap.get(w);
          if (bs) bs.add(v);
          else blockedMap.set(w, new Set([v]));
        }
      }
      pathStack.pop();
      return found;
    };
    for (const s of nodes) {
      blocked.clear();
      blockedMap.clear();
      circuit(s, s);
    }
  }
  return [...cycles].sort();
}

/* ---- Source Map 解析与密钥溯源 ---- */

const B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_LOOKUP = new Int8Array(128).fill(-1);
for (let i = 0; i < B64_CHARS.length; i++) B64_LOOKUP[B64_CHARS.charCodeAt(i)] = i;

function decodeVlqSegment(seg, pos) {
  let result = 0;
  let shift = 0;
  let continuation;
  do {
    if (pos >= seg.length) return null;
    const code = seg.charCodeAt(pos++);
    const digit = code < 128 ? B64_LOOKUP[code] : -1;
    if (digit < 0) return null;
    continuation = (digit & 32) !== 0;
    // 用乘法避免 << 在 shift>=30 时的 32 位有符号溢出
    result += (digit & 31) * 2 ** shift;
    shift += 5;
  } while (continuation);
  const neg = (result & 1) === 1;
  // 先按无符号数右移丢弃符号位（最低位），再施加符号
  const magnitude = Math.floor(result / 2);
  return { value: neg ? -magnitude : magnitude, next: pos };
}

const SECRET_PATTERNS = [
  ["aws_key", /\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA)[A-Z0-9]{16}\b/g],
  ["github_token", /\bgh[pousr]_[A-Za-z0-9]{36,255}\b/g],
  ["stripe_key", /\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b/g],
  ["private_key", /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/gm],
];

function findSecretSpans(lineText) {
  const spans = [];
  for (const [kind, re] of SECRET_PATTERNS) {
    re.lastIndex = 0;
    let m;
    while ((m = re.exec(lineText)) !== null) {
      if (m[0].length === 0) {
        re.lastIndex += 1;
        continue;
      }
      spans.push({ kind, col0: m.index });
    }
  }
  return spans;
}

function resolveSource(sourceRoot, source) {
  if (source == null) return "";
  const s = String(source);
  if (!sourceRoot) return s;
  try {
    const base = sourceRoot.endsWith("/") ? sourceRoot : `${sourceRoot}/`;
    return new URL(s, base).href.replace(/^file:\/\//, "");
  } catch {
    return `${sourceRoot.replace(/\/$/, "")}/${s}`;
  }
}

function parseInlineMap(urlPart) {
  // data:application/json[;charset=...][;base64],<data>
  const comma = urlPart.indexOf(",");
  if (comma < 0) return null;
  const meta = urlPart.slice(0, comma);
  const payload = urlPart.slice(comma + 1);
  let text;
  if (/;base64/i.test(meta)) {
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
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function extractMappings(map, lineOffset, colOffset, sink) {
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const root = typeof map.sourceRoot === "string" ? map.sourceRoot : "";
  const mappings = typeof map.mappings === "string" ? map.mappings : "";
  let genLine = lineOffset;
  let prevSrcIdx = 0;
  let prevOrigLine = 0;
  let prevOrigCol = 0;

  for (const line of mappings.split(";")) {
    // VLQ 的生成列是相对当前行行首的增量，每行必须归零；源索引/源位置跨行累计
    let prevGenCol = 0;
    if (line.length > 0) {
      for (const seg of line.split(",")) {
        if (!seg) continue;
        let pos = 0;
        const r0 = decodeVlqSegment(seg, pos);
        if (!r0) continue;
        pos = r0.next;
        prevGenCol += r0.value;
        const r1 = decodeVlqSegment(seg, pos);
        if (!r1) continue;
        pos = r1.next;
        prevSrcIdx += r1.value;
        const r2 = decodeVlqSegment(seg, pos);
        if (!r2) continue;
        pos = r2.next;
        prevOrigLine += r2.value;
        const r3 = decodeVlqSegment(seg, pos);
        if (!r3) continue;
        prevOrigCol += r3.value;
        const srcRaw = sources[prevSrcIdx];
        const src = srcRaw != null ? resolveSource(root, srcRaw) : "";
        sink(genLine, prevGenCol + colOffset, prevSrcIdx, src, prevOrigLine, prevOrigCol);
      }
    }
    genLine += 1;
  }
}

function scanSourceMap(genFile, map, findings) {
  if (!map || typeof map !== "object") return;

  // 每个源文件中：origLine(0-based) -> 最小生成位置 { genLine1, genCol1 }
  // key 同时携带解析后的 origSource，避免索引映射分段间 srcIdx 冲突
  const perSource = new Map();
  const mkSink = (sourcesContent, sources, sourceRoot) =>
    (genLine0, genCol0, srcIdx, origSource, origLine0, _origCol0) => {
      const key = `${srcIdx}\u0000${origSource}`;
      let perFile = perSource.get(key);
      if (!perFile) {
        perFile = {
          origSource,
          content: typeof sourcesContent[srcIdx] === "string" ? sourcesContent[srcIdx] : null,
          lines: new Map(),
        };
        perSource.set(key, perFile);
      }
      const cand = { genLine1: genLine0 + 1, genCol1: genCol0 + 1 };
      const prev = perFile.lines.get(origLine0);
      if (!prev ||
        cand.genLine1 < prev.genLine1 ||
        (cand.genLine1 === prev.genLine1 && cand.genCol1 < prev.genCol1)) {
        perFile.lines.set(origLine0, cand);
      }
    };

  if (Array.isArray(map.sections)) {
    for (const sec of map.sections) {
      const off = sec.offset || {};
      const subMap = sec.map;
      if (!subMap) continue;
      if (Array.isArray(subMap.sections)) {
        scanSourceMap(genFile, subMap, findings);
        continue;
      }
      const subContent = Array.isArray(subMap.sourcesContent) ? subMap.sourcesContent : [];
      const subSources = Array.isArray(subMap.sources) ? subMap.sources : [];
      extractMappings(subMap, off.line || 0, off.column || 0,
        mkSink(subContent, subSources, subMap.sourceRoot || ""));
    }
  } else {
    const content = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
    const sources = Array.isArray(map.sources) ? map.sources : [];
    extractMappings(map, 0, 0, mkSink(content, sources, map.sourceRoot || ""));
  }

  // key: origSource|origLine1|kind -> 最小生成位置的发现
  const best = new Map();
  for (const perFile of perSource.values()) {
    const content = perFile.content;
    if (typeof content !== "string") continue;
    const srcLines = content.split("\n");
    // 单行密钥：按映射到的源码行精准检测
    for (const [origLine0, pos] of perFile.lines) {
      const lineText = srcLines[origLine0];
      if (typeof lineText !== "string") continue;
      for (const sp of findSecretSpans(lineText)) {
        if (sp.kind === "private_key") continue; // PEM 多行块走全文检测
        const key = `${perFile.origSource}\u0000${origLine0 + 1}\u0000${sp.kind}`;
        const candidate = {
          gen_line: pos.genLine1,
          gen_col: pos.genCol1,
          orig_source: perFile.origSource,
          orig_line: origLine0 + 1,
          kind: sp.kind,
        };
        const prev = best.get(key);
        if (!prev ||
          candidate.gen_line < prev.gen_line ||
          (candidate.gen_line === prev.gen_line && candidate.gen_col < prev.gen_col)) {
          best.set(key, candidate);
        }
      }
    }
    // 多行 PEM 私钥：全文匹配，按起始行号回溯映射点
    const pemRe = /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/g;
    let pm;
    while ((pm = pemRe.exec(content)) !== null) {
      const before = content.slice(0, pm.index);
      const startLine0 = before.length === 0 ? 0 : before.split("\n").length - 1;
      const pos = perFile.lines.get(startLine0);
      if (!pos) continue;
      const key = `${perFile.origSource}\u0000${startLine0 + 1}\u0000private_key`;
      const candidate = {
        gen_line: pos.genLine1,
        gen_col: pos.genCol1,
        orig_source: perFile.origSource,
        orig_line: startLine0 + 1,
        kind: "private_key",
      };
      const prev = best.get(key);
      if (!prev ||
        candidate.gen_line < prev.gen_line ||
        (candidate.gen_line === prev.gen_line && candidate.gen_col < prev.gen_col)) {
        best.set(key, candidate);
      }
    }
  }
  for (const v of best.values()) findings.push({ gen_file: genFile, ...v });
}

function scanCodeFile(genFile, fullPath, findings) {
  let content;
  try {
    content = fs.readFileSync(fullPath, "utf8");
  } catch {
    return;
  }
  // 最后一条 sourceMappingURL 注释（行注释与块注释）
  let last = null;
  let m;
  const lineRe = /\/\/[#@]\s*sourceMappingURL=(\S+)\s*$/gm;
  while ((m = lineRe.exec(content)) !== null) last = m[1];
  if (!last) {
    const blockRe = /\/\*#\s*sourceMappingURL=(\S+)\s*\*\//gm;
    while ((m = blockRe.exec(content)) !== null) last = m[1];
  }
  if (!last) return;

  if (last.startsWith("data:")) {
    const map = parseInlineMap(last.slice(5));
    if (map) scanSourceMap(genFile, map, findings);
    return;
  }
  // 外链：剥离 ?query / #hash
  const rel = last.split("?")[0].split("#")[0];
  const mapObj = readJsonSafe(path.resolve(path.dirname(fullPath), rel));
  if (mapObj) scanSourceMap(genFile, mapObj, findings);
}

export function auditDist(distDir) {
  const mp = path.join(distDir, "auth-manifest.json");
  const manifest = readJsonSafe(mp) || {};
  const adapters = manifest.adapters && typeof manifest.adapters === "object" ? manifest.adapters : {};
  const modules = manifest.modules && typeof manifest.modules === "object" ? manifest.modules : {};

  const referenced = new Set();
  if (manifest.sdkEntry?.file) referenced.add(manifest.sdkEntry.file);
  if (typeof manifest.oidcConfigFile === "string") referenced.add(manifest.oidcConfigFile);
  for (const v of Object.values(adapters)) if (v?.file) referenced.add(v.file);
  for (const v of Object.values(modules)) if (v?.file) referenced.add(v.file);

  // orphan_assets：递归扫描 assets/ 下全部 .js/.mjs/.json/.map
  const orphanAssets = collectFiles(path.join(distDir, "assets"), SCAN_EXTS)
    .map((p) => `assets/${p}`)
    .filter((rel) => !referenced.has(rel))
    .sort();

  const brokenRefs = [];
  const brokenSeen = new Set();
  const addBroken = (entry, ref, reason) => {
    const key = `${entry}\u0000${ref}\u0000${reason}`;
    if (brokenSeen.has(key)) return;
    brokenSeen.add(key);
    brokenRefs.push({ entry, ref, reason });
  };

  const sriFailures = [];
  const sriSeen = new Set();
  const addSri = (entry, file, reason) => {
    const key = `${entry}\u0000${reason}`;
    if (sriSeen.has(key)) return;
    sriSeen.add(key);
    sriFailures.push({ entry, file, reason });
  };

  const checkFile = (id, entry, requireStrong) => {
    const file = entry?.file;
    if (typeof file !== "string") return;
    const fp = path.join(distDir, file);
    if (!fs.existsSync(fp)) {
      addBroken(id, file, "missing_file");
      return;
    }
    const integrity = entry.integrity;
    const m = typeof integrity === "string" ? SRI_RE.exec(integrity) : null;
    if (m) {
      const got = crypto.createHash(m[1]).update(fs.readFileSync(fp)).digest("base64");
      if (got !== m[2]) addSri(id, file, "mismatch");
    }
    if (requireStrong) {
      const strong = typeof integrity === "string" &&
        /^(sha384|sha512)-[A-Za-z0-9+/=]+$/.test(integrity);
      if (!strong) addSri(id, file, "weak_or_missing_sri");
    }
  };

  checkFile("sdkEntry", manifest.sdkEntry, true);
  for (const [k, v] of Object.entries(adapters)) checkFile(k, v, true);
  for (const [k, v] of Object.entries(modules)) checkFile(k, v, v?.isCritical === true);

  if (typeof manifest.oidcConfigFile === "string") {
    const fp = path.join(distDir, manifest.oidcConfigFile);
    if (!fs.existsSync(fp)) addBroken("oidcConfigFile", manifest.oidcConfigFile, "missing_file");
  }

  const knownKeys = new Set([...Object.keys(adapters), ...Object.keys(modules)]);
  for (const [id, v] of Object.entries(adapters)) {
    for (const dep of v?.imports || []) {
      if (!knownKeys.has(dep)) addBroken(id, dep, "missing_key");
    }
  }
  for (const [id, v] of Object.entries(modules)) {
    for (const dep of v?.imports || []) {
      if (!knownKeys.has(dep)) addBroken(id, dep, "missing_key");
    }
  }

  // scopes 对账
  let supportedScopes = null;
  if (typeof manifest.oidcConfigFile === "string") {
    const cfg = readJsonSafe(path.join(distDir, manifest.oidcConfigFile));
    if (cfg && Array.isArray(cfg.scopes_supported)) supportedScopes = new Set(cfg.scopes_supported);
  }
  if (supportedScopes) {
    for (const [id, v] of Object.entries(adapters)) {
      for (const sc of v?.scopes || []) {
        if (!supportedScopes.has(sc)) addBroken(id, sc, "undeclared_scope");
      }
    }
  }
  brokenRefs.sort((a, b) =>
    `${a.entry}\u0000${a.ref}\u0000${a.reason}`.localeCompare(`${b.entry}\u0000${b.ref}\u0000${b.reason}`));

  // import_cycles：合并 adapters/modules 的 imports 构造有向图
  const graph = new Map();
  const addNode = (k, imports) => {
    if (!graph.has(k)) graph.set(k, new Set());
    for (const d of imports || []) {
      if (!graph.has(d)) graph.set(d, new Set());
      graph.get(k).add(d);
    }
  };
  for (const [k, v] of Object.entries(adapters)) addNode(k, v?.imports);
  for (const [k, v] of Object.entries(modules)) addNode(k, v?.imports);
  const importCycles = findImportCycles(graph);

  // secret_findings：递归扫描 dist 下全部 .js/.mjs 的 sourceMappingURL
  const secretFindings = [];
  for (const rel of collectFiles(distDir, CODE_EXTS)) {
    scanCodeFile(rel, path.join(distDir, rel), secretFindings);
  }
  secretFindings.sort((a, b) =>
    `${a.gen_file}\u0000${a.gen_line}\u0000${a.gen_col}\u0000${a.kind}`
      .localeCompare(`${b.gen_file}\u0000${b.gen_line}\u0000${b.gen_col}\u0000${b.kind}`));

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: importCycles,
    secret_findings: secretFindings,
  };
}

/* ============================ bench ============================ */

function runBench() {
  const t0 = performance.now();
  const clients = [];
  for (let i = 0; i < 160; i++) {
    clients.push({
      client_id: `cli_${i}`,
      redirect_uris: [
        `https://app${i}.public.test/cb`,
        ...(i % 5 === 0 ? [`https://*.evil.test/cb`, `http://127.0.0.1/cb`] : []),
      ],
      grant_types: i % 6 === 0 ? ["authorization_code", "implicit"] : ["authorization_code"],
      response_types: i % 7 === 0 ? ["code", "id_token token"] : ["code"],
      require_pkce: i % 4 !== 0,
      pkce_method: i % 8 === 0 ? "plain" : "S256",
      client_secret: i % 9 === 0 ? "hardcoded_secret_123" : "vault:secret/oauth",
    });
  }
  const sample = {
    provider: {
      issuer: "https://idp.public.test",
      jwks_uri: "https://idp.public.test/.well-known/jwks.json",
      token_endpoint: "https://idp.public.test/token",
      id_token_signing_alg_values_supported: ["RS256", "none", "HS256"],
      code_challenge_methods_supported: ["S256", "plain"],
    },
    clients,
  };
  for (let r = 0; r < 10; r++) cleanConfig(sample);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "oauthguard-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const ep = Buffer.from("export const auth=1;\n");
    fs.writeFileSync(path.join(assets, "auth-sdk.js"), ep);
    fs.writeFileSync(path.join(assets, "oidc.json"), JSON.stringify({ scopes_supported: ["openid", "profile", "email"] }));
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const modules = {};
    for (let i = 0; i < 30; i++) {
      const b = Buffer.from(`export const m${i}=${i};\n`);
      const rel = `assets/m${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      modules[`m${i}`] = { file: rel, isCritical: i % 2 === 0, imports: i > 0 ? [`m${i - 1}`] : [], integrity: sri(b) };
    }
    const adapters = {};
    for (let i = 0; i < 20; i++) {
      const b = Buffer.from(`export const a${i}=${i};\n`);
      const rel = `assets/a${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      adapters[`a${i}`] = { file: rel, scopes: ["openid"], imports: ["m0"], integrity: sri(b) };
    }
    fs.writeFileSync(
      path.join(tmp, "auth-manifest.json"),
      JSON.stringify({
        sdkEntry: { file: "assets/auth-sdk.js", integrity: sri(ep) },
        oidcConfigFile: "assets/oidc.json",
        adapters,
        modules,
      }),
    );
    for (let k = 0; k < 5; k++) auditDist(tmp);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  const dt = (performance.now() - t0) / 1000;
  if (process.env.OAUTHGUARD_MEM === "1") {
    const peakBytes = Math.max(process.resourceUsage().maxRSS * 1024, process.memoryUsage().rss);
    console.log(JSON.stringify({ ok: true, elapsed_sec: Number(dt.toFixed(4)), peak_rss_mib: Number((peakBytes / 1024 / 1024).toFixed(2)) }));
  } else {
    console.log(JSON.stringify({ ok: true, elapsed_sec: Number(dt.toFixed(4)) }));
  }
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  const [, , cmd, arg] = process.argv;
  if (cmd === "clean") console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(arg, "utf8")))));
  else if (cmd === "audit") console.log(JSON.stringify(auditDist(arg)));
  else if (cmd === "bench") runBench();
  else { console.error("usage: node oauthguard.mjs <clean|audit|bench> [path]"); process.exit(2); }
}
